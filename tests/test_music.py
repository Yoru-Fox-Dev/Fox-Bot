import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from cogs.music import GuildMusicState, Music, Track, format_duration, resolve_ffmpeg


class MusicStateTests(unittest.TestCase):
    def test_volume_clamping(self):
        state = GuildMusicState()
        self.assertEqual(state.volume, 1.00)
        for _ in range(15):
            state.adjust_volume(0.10)
        self.assertEqual(state.volume, 1.50)
        for _ in range(20):
            state.adjust_volume(-0.10)
        self.assertEqual(state.volume, 0.10)

    def test_loop_cycle(self):
        state = GuildMusicState()
        self.assertEqual(state.loop_mode, "off")
        self.assertEqual(state.cycle_loop(), "track")
        self.assertEqual(state.cycle_loop(), "queue")
        self.assertEqual(state.cycle_loop(), "off")

    def test_format_duration(self):
        self.assertEqual(format_duration(None), "Live / Unknown")
        self.assertEqual(format_duration(65), "1:05")
        self.assertEqual(format_duration(3661), "1:01:01")

    def test_resolve_ffmpeg_prefers_system_binary(self):
        with patch("cogs.music.shutil.which", return_value="/usr/bin/ffmpeg"):
            self.assertEqual(resolve_ffmpeg(), "/usr/bin/ffmpeg")


class Music247IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_keeps_247_connection(self):
        bot = MagicMock()
        bot.get_cog.return_value = SimpleNamespace(voice_channels={"111": 222})
        cog = Music(bot)

        state = cog.get_state(111)
        state.queue.append(Track(title="Song", webpage_url="https://example.com", duration=120, requester_id=1))
        state.current = Track(title="Now", webpage_url="https://example.com/now", duration=90, requester_id=1)

        vc = MagicMock()
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        vc.stop = MagicMock()
        vc.disconnect = AsyncMock()

        guild = MagicMock()
        guild.id = 111
        guild.voice_client = vc

        await cog.stop_playback(guild, actor_id=1)
        vc.stop.assert_called_once()
        vc.disconnect.assert_not_awaited()
        self.assertEqual(len(state.queue), 0)
        self.assertIsNone(state.current)
        self.assertIsNone(state.idle_task)


if __name__ == "__main__":
    unittest.main()
