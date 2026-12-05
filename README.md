# NIGHT FOX Discord Admin Bot

## Windows setup

Run `setup.bat`. It installs Python 3.12 using `winget` if Python 3.11+ is unavailable, creates `.venv`, and installs dependencies. Add your Discord bot token to `.env`, then run `run.bat`. The bot token is never stored in source code; keep `.env` private.

Enable the **Server Members Intent** in the Discord Developer Portal for the bot. The app also requests guild reaction events. Invite it with `bot` and `applications.commands` scopes and grant Manage Roles, Manage Channels, View Channels, Read Message History, Send Messages, and Add Reactions. Put the bot's role above `✅ Verified` and any roles it must create.

## Railway deployment

Push the project source to GitHub, then create a Railway service from that repository. `railpack.json` selects Python and starts the long-running bot with `python bot.py`; `.python-version` requests Python 3.12. In Railway Variables, add `DISCORD_TOKEN` with the bot token and optionally `LOG_LEVEL=INFO`. Do not upload `.env` or `.venv`. This is a Discord gateway bot, so it does not need an HTTP port or public domain. Railway hosting is subject to the account's current compute plan and usage charges.

## Verification commands

- `/setup apply` — preview and confirm creation of configured categories, channels, and roles.
- `/verify post` — create or find the verification post in the configured verification channel; reacting with ✅ grants `✅ Verified`.
- `/verify access-preview` — preview visibility changes.
- `/verify access-apply` — show the same preview and require the confirmation button before applying.

The access setup denies `View Channel` to `@everyone` on server categories/channels, allows it for `✅ Verified` on member channels, and keeps welcome and verification visible to everyone. Configured private management channels remain hidden from Verified. Other overwrite bits are preserved. Member-specific View Channel grants are reported and preserved, so check the preview for exceptions. Staff roles may need their own allow overwrites to view private management channels.

## Welcome message

`config/server_layout.json` controls the welcome message. Set `welcome.gif_url` to an image/GIF URL. Set `template_banner_enabled` to `true` and `template_banner_url` to show the optional banner thumbnail. The custom GIF is shown as the main embed image. Use a direct `https://` image URL. Set `enabled` to `false` to turn welcomes off. The welcome message is sent to the configured welcome channel.

## Configuration and safety

Edit `config/server_layout.json` to change layout, role names/colors, verification emoji/text, welcome formatting, and media URLs. The bot never grants Administrator. Setup creation and visibility changes require explicit interaction confirmation. Nothing is deleted, renamed, or moved automatically. Verification access changes only the View Channel overwrite bit and logs the administrative action. If Discord fails partway through an operation, inspect `/setup status` or rerun the relevant preview.

Run `python -m unittest discover -s tests` for local configuration/planner checks. Development has not connected to a Discord server.
