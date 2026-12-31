# McxBot 🤖

Discord bot for **YT MCxSUPERX** community (`Made by RockSky1`).
Emoji manager, AutoMod (abuse/spam flood/invisible spam), auto role sync, animated welcome card and live member-count channel.

## Features
- `/emojis list` — show all custom emojis
- `/emojis add all|static|animated|allure` — upload curated packs (respects 50-emoji guild limit)
- `/automod on|off|status|reset` — spam/abuse monitor with escalation: 1st → 5 min mute, 2nd → 10 min mute, 3rd+ → 1 day mute (resets after 24h)
- `/roles sync` — give Member role to every member missing it
- `/roles info` — role styling overview
- Animated welcome card on member join + auto Member role (needs Server Members intent)
- Member-count voice channel updater (`📊・ᴍᴇᴍʙᴇʀꜱ: N`)
- Full server setup script: roles, channels, AutoMod rules, profile, starter messages

## Requirements
- Python 3.10+
- Bot token from [Discord Developer Portal](https://discord.com/developers/applications)
- Enable **Message Content Intent** and **Server Members Intent** in Developer Portal → Bot → Privileged Gateway Intents for full AutoMod + welcome/auto-role on join.

## Invite the bot (important for slash commands)
Re-invite with **both** `bot` and `applications.commands` scopes, otherwise slash commands won't appear/respond:
https://discord.com/oauth2/authorize?client_id=1588077382986633358&scope=bot+applications.commands&permissions=8

## Run
```bash
pip install -r requirements.txt
export DISCORD_BOT_TOKEN="your-bot-token"
export DISCORD_GUILD_ID="1588073372632350734"
python3 scripts/discord_bot.py
```
Without privileged intents the bot runs in LIMITED mode (slash commands + REST polling AutoMod still work).

## Server setup
```bash
export DISCORD_BOT_TOKEN="your-bot-token"
python3 scripts/discord_server_setup.py --guild-id 1588073372632350734
```
Creates/updates roles (`Owner`, `Admin`, `Moderator`, `Helper`, `Content`, `Media`, `MCX BESTIE`, `VIP`, `Member`, `Bots`, `Muted`), categories, channels, AutoMod rules and starter messages.

## Emoji packs
```bash
python3 scripts/discord_upload_emoji_packs.py --guild-id 1588073372632350734 \
  --emojigg /path/to/emojigg-emojis.zip \
  --allure "/path/to/Allure Emoji Pack.zip"
```

## Assets
`scripts/assets/logo.gif` and `scripts/assets/welcome_banner.gif` are used for the animated welcome card.

Made by **RockSky1** ✨
