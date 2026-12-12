import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from cogs import uid_manager as uid_cog


class _FakeResponseCtx:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        return self._payload


def _make_member(*, user_id: int = 1001, admin: bool = False, roles: list[str] | None = None):
    member = MagicMock(spec=discord.Member)
    member.id = user_id
    member.mention = f"<@{user_id}>"
    member.__str__.return_value = f"user_{user_id}"
    member.guild_permissions = SimpleNamespace(administrator=admin)
    member.roles = [SimpleNamespace(name=name) for name in (roles or [])]
    return member


def _make_interaction(*, guild_id: int = 111, channel_id: int = 222, member=None, allowed_channel=None):
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.get_channel.return_value = allowed_channel

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = channel_id
    channel.mention = f"<#{channel_id}>"

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.channel = channel
    interaction.channel_id = channel_id
    interaction.user = member or _make_member(admin=True)
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    return interaction


class UidChannelPersistenceTests(unittest.TestCase):
    def test_save_and_load_uid_channels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_file = Path(tmpdir) / "uid_channels.json"
            with patch.object(uid_cog, "UID_CHANNELS_FILE", temp_file):
                self.assertEqual(uid_cog.load_uid_channels(), {})
                uid_cog.save_uid_channels({"12345": 67890})
                self.assertEqual(uid_cog.load_uid_channels(), {"12345": 67890})

    def test_load_corrupt_json_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_file = Path(tmpdir) / "uid_channels.json"
            temp_file.write_text("{broken", encoding="utf-8")
            with patch.object(uid_cog, "UID_CHANNELS_FILE", temp_file):
                self.assertEqual(uid_cog.load_uid_channels(), {})


class UidManagerTests(unittest.IsolatedAsyncioTestCase):
    def _make_cog(self, uid_channels: dict[str, int] | None = None):
        bot = MagicMock()
        with patch.object(uid_cog, "load_uid_channels", return_value=dict(uid_channels or {})):
            return uid_cog.UidManager(bot)

    async def test_setup_uid_sets_current_channel_and_persists(self):
        cog = self._make_cog()
        interaction = _make_interaction(guild_id=111, channel_id=555, member=_make_member(admin=True))

        with patch.object(uid_cog, "save_uid_channels") as save_mock:
            await cog.setup_uid.callback(cog, interaction, None)

        self.assertEqual(cog.uid_channels, {"111": 555})
        save_mock.assert_called_once_with({"111": 555})
        interaction.response.send_message.assert_awaited_once()
        sent_text = interaction.response.send_message.await_args.args[0]
        self.assertIn("<#555>", sent_text)

    async def test_setup_uid_sets_specified_channel(self):
        cog = self._make_cog()
        interaction = _make_interaction(guild_id=111, channel_id=555, member=_make_member(admin=True))
        target = MagicMock(spec=discord.TextChannel)
        target.id = 777
        target.mention = "<#777>"

        with patch.object(uid_cog, "save_uid_channels") as save_mock:
            await cog.setup_uid.callback(cog, interaction, target)

        self.assertEqual(cog.uid_channels, {"111": 777})
        save_mock.assert_called_once_with({"111": 777})

    async def test_setup_uid_rejects_non_admin(self):
        cog = self._make_cog()
        interaction = _make_interaction(member=_make_member(admin=False, roles=["client"]))

        with patch.object(uid_cog, "save_uid_channels") as save_mock:
            await cog.setup_uid.callback(cog, interaction, None)

        save_mock.assert_not_called()
        self.assertEqual(cog.uid_channels, {})
        interaction.response.send_message.assert_awaited_once()
        self.assertIn("Administrator", interaction.response.send_message.await_args.args[0])

    async def test_uid_blocked_in_wrong_channel_for_client_and_admin(self):
        cog = self._make_cog({"111": 555})
        allowed = SimpleNamespace(id=555, mention="<#555>")

        for member in (_make_member(user_id=2001, admin=False, roles=["client"]), _make_member(user_id=2002, admin=True)):
            interaction = _make_interaction(guild_id=111, channel_id=999, member=member, allowed_channel=allowed)
            await cog.add_uid.callback(cog, interaction, "12345678", None)
            interaction.response.send_message.assert_awaited_once()
            self.assertIn("<#555>", interaction.response.send_message.await_args.args[0])
            interaction.response.defer.assert_not_awaited()

        # Wrong channel must not consume client cooldown
        self.assertEqual(cog.get_remaining_cooldown(111, 2001), 0.0)

    async def test_uid_rate_limit_for_client_and_bypass_for_admin(self):
        cog = self._make_cog({"111": 555})
        fake_session = MagicMock()
        fake_session.post.return_value = _FakeResponseCtx(200, {"ok": True, "record": {"expires_at": None}})
        cog._get_session = AsyncMock(return_value=fake_session)
        cog._get_api_config = MagicMock(return_value=("https://example.workers.dev", "secret"))

        client_member = _make_member(user_id=3001, admin=False, roles=["client"])
        admin_member = _make_member(user_id=3002, admin=True)

        # First call by client at t=1000 succeeds
        with patch.object(uid_cog.time_module, "monotonic", return_value=1000.0):
            i1 = _make_interaction(guild_id=111, channel_id=555, member=client_member)
            await cog.add_uid.callback(cog, i1, "12345678", "1h")
            i1.response.defer.assert_awaited_once()
            i1.followup.send.assert_awaited_once()

        # Second call by client at t=1025 is rate-limited (35s remaining)
        with patch.object(uid_cog.time_module, "monotonic", return_value=1025.0):
            i2 = _make_interaction(guild_id=111, channel_id=555, member=client_member)
            await cog.add_uid.callback(cog, i2, "87654321", "1h")
            i2.response.defer.assert_not_awaited()
            i2.response.send_message.assert_awaited_once()
            self.assertIn("35s", i2.response.send_message.await_args.args[0])

        # Third call by client at t=1060 succeeds again
        with patch.object(uid_cog.time_module, "monotonic", return_value=1060.0):
            i3 = _make_interaction(guild_id=111, channel_id=555, member=client_member)
            await cog.add_uid.callback(cog, i3, "87654321", "1h")
            i3.response.defer.assert_awaited_once()
            i3.followup.send.assert_awaited_once()

        # Admin can call back-to-back with no cooldown
        with patch.object(uid_cog.time_module, "monotonic", return_value=1000.0):
            a1 = _make_interaction(guild_id=111, channel_id=555, member=admin_member)
            await cog.add_uid.callback(cog, a1, "12345678", None)
            a1.response.defer.assert_awaited_once()
            a2 = _make_interaction(guild_id=111, channel_id=555, member=admin_member)
            await cog.add_uid.callback(cog, a2, "87654321", None)
            a2.response.defer.assert_awaited_once()

    async def test_invalid_uid_does_not_consume_cooldown(self):
        cog = self._make_cog({"111": 555})
        client_member = _make_member(user_id=4001, admin=False, roles=["client"])
        interaction = _make_interaction(guild_id=111, channel_id=555, member=client_member)

        await cog.add_uid.callback(cog, interaction, "not_a_uid", None)
        interaction.response.send_message.assert_awaited_once()
        self.assertEqual(cog.get_remaining_cooldown(111, 4001), 0.0)


if __name__ == "__main__":
    unittest.main()
