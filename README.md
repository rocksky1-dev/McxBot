# McxBot 🤖

Discord bot for **YT MCxSUPERX** community (`Made by RockSky1`).
Emoji manager, AutoMod (abuse/spam flood/invisible spam), auto role sync, animated welcome card and live member-count channel.

## Features
- `/emojis list` — show all custom emojis
- `/emojis add all|static|animated|allure` — upload curated packs (respects 50-emoji guild limit)
- `/automod on|off|status|reset` — spam/abuse monitor with escalation: 1st → 5 min mute, 2nd → 10 min mute, 3rd+ → 1 day mute (resets after 24h)
- `/roles sync` — give Member role to every member missing it
- `/roles info` — role styling overview
- `/ai <prompt>` — **McxBot** AI assistant (NVIDIA NIM, made by RockSky1). Staff/owner get **agentic mode** with **58 real tools**: roles (list/assign/remove/create/edit/move/bulk), moderation (timeout/kick/ban/warn/purge), send message in any channel, DM one user / role / everyone, channel & thread management, emoji upload/delete, embeds, audit log, AutoMod toggle and more. Normal members get AI chat.
- **Vision:** attach an image/GIF to `/ai` or mention/reply to the bot with media — McxBot analyzes it.
- **AI 60s chat scanner:** every minute new messages in member chat channels (text + images/GIFs) are analyzed; abuse/NSFW/scam gets instant 5-min timeout + full report in `mod-logs` + DM report to owners (**MCXSUPERX** `mcxsuperx__90059` and **RockSky1** `rocksky1`) saying who abused.
- **Identity scanner:** AI knows every caller (Discord username, ID, roles, join date, warnings) and has top-priority owner identity — MCXSUPERX `mcxsuperx__90059` (#1) and RockSky1 `rocksky1` (#2, bot maker). Asking "MCX kon hai" / pinging MCX gives full YouTube links + details embed. DMs are supported too (owners can run agent actions in DM).
- `/ping` — latency + live bot status (AI, AutoMod, uptime, boosts)
- Mention the bot or reply to its message to chat with AI (staff can also give natural-language commands like "give @user Helper role")
- Custom welcome + boost messages (channel + DM), boost streak/level-up celebration, automatic Booster role
- Animated welcome card on member join + auto Member role (needs Server Members intent)
- Member-count voice channel updater (`📊・ᴍᴇᴍʙᴇʀꜱ: N`)
- Full server setup script: roles, channels, AutoMod rules, profile, starter messages

## Requirements
- Python 3.10+
- Bot token from [Discord Developer Portal](https://discord.com/developers/applications)
- AI features use **NVIDIA NIM** (`NVIDIA_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b`); add `NVIDIA_API_KEY` in Render env.
- Enable **Message Content Intent** and **Server Members Intent** in Developer Portal → Bot → Privileged Gateway Intents for full AutoMod + welcome/auto-role on join.

## Invite the bot (important for slash commands)
Re-invite with **both** `bot` and `applications.commands` scopes, otherwise slash commands won't appear/respond:
https://discord.com/oauth2/authorize?client_id=1588077382986633358&scope=bot+applications.commands&permissions=8

## Run
```bash
pip install -r requirements.txt
export DISCORD_BOT_TOKEN="your-bot-token"
export DISCORD_GUILD_ID="1588073372632350734"
export NVIDIA_API_KEY="nvapi-your-key"   # AI ke liye (optional; bina key AI reply nahi karega)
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
