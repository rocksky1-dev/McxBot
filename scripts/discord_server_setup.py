#!/usr/bin/env python3
"""
Discord server auto-setup for a Minecraft YouTuber community.

Creates a brand-new Discord server (guild) via the Discord REST API using a
Bot token, then fills it with roles, categories, channels, permission
overwrites, and starter messages (rules / welcome / socials).

Requirements:
  - Python 3.8+ (standard library only, no pip packages needed)
  - A Discord Bot token (https://discord.com/developers/applications)
  - The bot must be in fewer than 10 servers (Discord limit for POST /guilds)

Usage:
  export DISCORD_BOT_TOKEN="your-bot-token"
  python3 scripts/discord_server_setup.py --name "YourName MC"

Options:
  --name "..."        Server name (default: "Minecraft with YouTuber")
  --icon path.png     Optional server icon (png/jpg)
  --token TOKEN       Bot token (or env DISCORD_BOT_TOKEN)
  --dry-run           Print the plan without calling the Discord API
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request

API_BASE = "https://discord.com/api/v10"

# ---------------------------------------------------------------------------
# Permission bitfields
# ---------------------------------------------------------------------------

PERM_BITS = {
    "CREATE_INSTANT_INVITE": 1 << 0,
    "KICK_MEMBERS": 1 << 1,
    "BAN_MEMBERS": 1 << 2,
    "ADMINISTRATOR": 1 << 3,
    "MANAGE_CHANNELS": 1 << 4,
    "MANAGE_GUILD": 1 << 5,
    "ADD_REACTIONS": 1 << 6,
    "VIEW_AUDIT_LOG": 1 << 7,
    "PRIORITY_SPEAKER": 1 << 8,
    "STREAM": 1 << 9,
    "VIEW_CHANNEL": 1 << 10,
    "SEND_MESSAGES": 1 << 11,
    "SEND_TTS_MESSAGES": 1 << 12,
    "MANAGE_MESSAGES": 1 << 13,
    "EMBED_LINKS": 1 << 14,
    "ATTACH_FILES": 1 << 15,
    "READ_MESSAGE_HISTORY": 1 << 16,
    "MENTION_EVERYONE": 1 << 17,
    "USE_EXTERNAL_EMOJIS": 1 << 18,
    "VIEW_GUILD_INSIGHTS": 1 << 19,
    "CONNECT": 1 << 20,
    "SPEAK": 1 << 21,
    "MUTE_MEMBERS": 1 << 22,
    "DELEGATE": 1 << 23,
    "MOVE_MEMBERS": 1 << 24,
    "USE_VAD": 1 << 25,
    "CHANGE_NICKNAME": 1 << 26,
    "MANAGE_NICKNAMES": 1 << 27,
    "MANAGE_ROLES": 1 << 28,
    "MANAGE_WEBHOOKS": 1 << 29,
    "MANAGE_GUILD_EXPRESSIONS": 1 << 30,
    "USE_APPLICATION_COMMANDS": 1 << 31,
    "REQUEST_TO_SPEAK": 1 << 32,
    "MANAGE_EVENTS": 1 << 33,
    "MANAGE_THREADS": 1 << 34,
    "CREATE_PUBLIC_THREADS": 1 << 35,
    "CREATE_PRIVATE_THREADS": 1 << 36,
    "USE_EXTERNAL_STICKERS": 1 << 37,
    "SEND_MESSAGES_IN_THREADS": 1 << 38,
    "USE_EMBEDDED_ACTIVITIES": 1 << 39,
    "MODERATE_MEMBERS": 1 << 40,
    "VIEW_CREATOR_MONETIZATION_ANALYTICS": 1 << 41,
    "USE_SOUNDBOARD": 1 << 42,
    "CREATE_GUILD_EXPRESSIONS": 1 << 43,
    "CREATE_EVENTS": 1 << 44,
    "USE_EXTERNAL_SOUNDS": 1 << 45,
    "SEND_VOICE_MESSAGES": 1 << 46,
    "SEND_POLLS": 1 << 49,
}


def P(*names: str) -> int:
    """Combine permission names into a single bitfield int."""
    value = 0
    for name in names:
        if name not in PERM_BITS:
            raise KeyError(f"Unknown permission: {name}")
        value |= PERM_BITS[name]
    return value


# ---------------------------------------------------------------------------
# Server plan
# ---------------------------------------------------------------------------

EVERYONE_BASE = P(
    "VIEW_CHANNEL",
    "READ_MESSAGE_HISTORY",
    "SEND_MESSAGES",
    "SEND_MESSAGES_IN_THREADS",
    "CREATE_PUBLIC_THREADS",
    "ADD_REACTIONS",
    "EMBED_LINKS",
    "ATTACH_FILES",
    "USE_EXTERNAL_EMOJIS",
    "USE_EXTERNAL_STICKERS",
    "USE_APPLICATION_COMMANDS",
    "CONNECT",
    "SPEAK",
    "STREAM",
    "USE_VAD",
    "CHANGE_NICKNAME",
    "CREATE_INSTANT_INVITE",
    "SEND_VOICE_MESSAGES",
    "SEND_POLLS",
)

# Role definitions. "everyone" is a special key that maps to the @everyone role.
ROLES = [
    {
        "key": "owner",
        "name": "✦ ┃ ᴏᴡɴᴇʀ",
        "color": 0xF1C40F,
        "hoist": True,
        "mentionable": False,
        "allow": ["ADMINISTRATOR"],
    },
    {
        "key": "admin",
        "name": "⚡ ┃ ᴀᴅᴍɪɴ",
        "color": 0xE74C3C,
        "hoist": True,
        "mentionable": False,
        "allow": ["ADMINISTRATOR"],
    },
    {
        "key": "moderator",
        "name": "🛡️ ┃ ᴍᴏᴅᴇʀᴀᴛᴏʀ",
        "color": 0x3498DB,
        "hoist": True,
        "mentionable": True,
        "allow": [
            "KICK_MEMBERS",
            "BAN_MEMBERS",
            "MANAGE_MESSAGES",
            "MODERATE_MEMBERS",
            "MANAGE_THREADS",
            "MANAGE_NICKNAMES",
            "VIEW_AUDIT_LOG",
            "MUTE_MEMBERS",
            "MOVE_MEMBERS",
            "DELEGATE",
            "MANAGE_EVENTS",
            "MANAGE_WEBHOOKS",
        ],
    },
    {
        "key": "content",
        "name": "🎬 ┃ ᴄᴏɴᴛᴇɴᴛ",
        "color": 0x2ECC71,
        "hoist": True,
        "mentionable": True,
        "allow": [
            "MANAGE_WEBHOOKS",
            "MANAGE_EVENTS",
            "MENTION_EVERYONE",
            "PRIORITY_SPEAKER",
            "EMBED_LINKS",
            "ATTACH_FILES",
        ],
    },
    {
        "key": "vip",
        "name": "💎 ┃ ᴠɪᴘ",
        "color": 0x9B59B6,
        "hoist": True,
        "mentionable": True,
        "allow": [
            "PRIORITY_SPEAKER",
            "USE_EXTERNAL_STICKERS",
            "USE_SOUNDBOARD",
            "USE_EMBEDDED_ACTIVITIES",
        ],
    },
    {
        "key": "booster",
        "name": "🚀 ┃ ʙᴏᴏꜱᴛᴇʀ",
        "color": 0xFF73FA,
        "hoist": True,
        "mentionable": True,
        "allow": [
            "PRIORITY_SPEAKER",
            "STREAM",
            "REQUEST_TO_SPEAK",
            "CREATE_PRIVATE_THREADS",
            "USE_EXTERNAL_STICKERS",
            "USE_SOUNDBOARD",
            "USE_EMBEDDED_ACTIVITIES",
        ],
    },
    {
        "key": "member",
        "name": "⛏️ ┃ ᴍᴇᴍʙᴇʀ",
        "color": 0x95A5A6,
        "hoist": False,
        "mentionable": False,
        "allow": [],
    },
    {
        "key": "bot",
        "name": "🤖 ┃ ʙᴏᴛꜱ",
        "color": 0x607D8B,
        "hoist": True,
        "mentionable": False,
        "allow": [],
    },
    {
        "key": "muted",
        "name": "🔇 ┃ ᴍᴜᴛᴇᴅ",
        "color": 0x555555,
        "hoist": False,
        "mentionable": False,
        "allow": ["VIEW_CHANNEL", "READ_MESSAGE_HISTORY", "CONNECT"],
        "deny": [
            "SEND_MESSAGES",
            "SEND_MESSAGES_IN_THREADS",
            "CREATE_PUBLIC_THREADS",
            "ADD_REACTIONS",
            "SPEAK",
            "STREAM",
            "USE_SOUNDBOARD",
            "SEND_VOICE_MESSAGES",
            "SEND_POLLS",
        ],
    },
]

# Categories and their channels.
# type: 0 = text, 2 = voice, 5 = announcement, 15 = forum
# overwrites: role_key -> {"allow": [...], "deny": [...]}
# Child channels inherit their category's overwrites (merged with their own).

CATEGORIES = [
    {
        "name": "╭・📢 ɪɴꜰᴏʀᴍᴀᴛɪᴏɴ",
        "overwrites": {
            "everyone": {"allow": ["VIEW_CHANNEL"], "deny": []},
        },
        "channels": [
            {"name": "👋┃ᴡᴇʟᴄᴏᴍᴇ", "type": 0, "read_only": True},
            {"name": "📜┃ʀᴜʟᴇꜱ", "type": 0, "read_only": True},
            {"name": "📢┃ᴀɴɴᴏᴜɴᴄᴇᴍᴇɴᴛꜱ", "type": 0, "read_only": True},
            {"name": "🎬┃ɴᴇᴡ-ᴠɪᴅᴇᴏꜱ", "type": 0, "read_only": True},
            {"name": "🔗┃ꜱᴏᴄɪᴀʟꜱ", "type": 0, "read_only": True},
        ],
    },
    {
        "name": "╭・💬 ᴄᴏᴍᴍᴜɴɪᴛʏ",
        "overwrites": {},
        "channels": [
            {"name": "💬┃ɢᴇɴᴇʀᴀʟ", "type": 0, "slowmode": 5},
            {"name": "⛏️┃ᴍɪɴᴇᴄʀᴀꜰᴛ-ᴄʜᴀᴛ", "type": 0, "slowmode": 5},
            {"name": "😂┃ᴍᴇᴍᴇꜱ", "type": 0, "slowmode": 10},
            {"name": "🎨┃ꜰᴀɴ-ᴀʀᴛ", "type": 0, "slowmode": 10},
            {"name": "💡┃ꜱᴜɢɢᴇꜱᴛɪᴏɴꜱ", "type": 0, "slowmode": 30},
            {"name": "🤖┃ʙᴏᴛ-ᴄᴏᴍᴍᴀɴᴅꜱ", "type": 0, "slowmode": 5},
            {"name": "🔊┃ɢᴇɴᴇʀᴀʟ ᴠᴄ", "type": 2},
            {"name": "🎮┃ɢᴀᴍɪɴɢ ᴠᴄ", "type": 2},
        ],
    },
    {
        "name": "╭・🎥 ᴄᴏɴᴛᴇɴᴛ & ꜱᴛʀᴇᴀᴍꜱ",
        "overwrites": {},
        "channels": [
            {"name": "📅┃ꜱᴛʀᴇᴀᴍ-ꜱᴄʜᴇᴅᴜʟᴇ", "type": 0, "read_only": True},
            {"name": "🔴┃ʟɪᴠᴇ-ꜱᴛʀᴇᴀᴍꜱ", "type": 0, "read_only": True},
            {"name": "📹┃ᴄʟɪᴘꜱ", "type": 0, "slowmode": 15},
            {"name": "📸┃ꜱᴄʀᴇᴇɴꜱʜᴏᴛꜱ", "type": 0, "slowmode": 15},
        ],
    },
    {
        "name": "╭・⛏️ ᴍɪɴᴇᴄʀᴀꜰᴛ / ꜱᴍᴘ",
        "overwrites": {},
        "channels": [
            {"name": "🏡┃ꜱᴍᴘ-ᴄʜᴀᴛ", "type": 0, "slowmode": 5},
            {"name": "🏗️┃ʙᴜɪʟᴅ-ꜱʜᴏᴡᴄᴀꜱᴇ", "type": 0, "slowmode": 10},
            {"name": "🌱┃ꜱᴇᴇᴅ-ꜱʜᴀʀɪɴɢ", "type": 0, "slowmode": 10},
            {"name": "🤝┃ʟꜰɢ", "type": 0, "slowmode": 10},
            {"name": "🎮┃ꜱᴍᴘ ᴠᴄ", "type": 2},
            {"name": "😴┃ᴀꜰᴋ", "type": 2},
        ],
    },
    {
        "name": "╭・🛠️ ꜱᴛᴀꜰꜰ",
        "overwrites": {
            "everyone": {"allow": [], "deny": ["VIEW_CHANNEL"]},
            "owner": {"allow": ["VIEW_CHANNEL"], "deny": []},
            "admin": {"allow": ["VIEW_CHANNEL"], "deny": []},
            "moderator": {"allow": ["VIEW_CHANNEL"], "deny": []},
        },
        "channels": [
            {"name": "📋┃ꜱᴛᴀꜰꜰ-ᴄʜᴀᴛ", "type": 0},
            {"name": "🚨┃ᴍᴏᴅ-ʟᴏɢꜱ", "type": 0},
            {
                "name": "📝┃ᴄᴏɴᴛᴇɴᴛ-ᴘʟᴀɴɴɪɴɢ",
                "type": 0,
                "extra_overwrites": {
                    "content": {"allow": ["VIEW_CHANNEL"], "deny": []},
                },
            },
            {"name": "🎧┃ꜱᴛᴀꜰꜰ ᴠᴄ", "type": 2},
        ],
    },
]

# Roles allowed to post in read-only channels.
POSTERS = ["owner", "admin", "moderator", "content"]

READ_ONLY_DENY = [
    "SEND_MESSAGES",
    "CREATE_PUBLIC_THREADS",
    "SEND_MESSAGES_IN_THREADS",
    "SEND_POLLS",
    "SEND_VOICE_MESSAGES",
]

YOUTUBE_URL = "https://www.youtube.com/@MCxSUPERx-1M"
CREDIT = "Made by RockSky1"

# Animated custom emojis generated with Pillow (uploaded as guild emojis).
EMOJI_NAMES = ["mcx_creeper", "mcx_diamond", "mcx_yt", "mcx_pickaxe", "mcx_heart", "mcx_lol"]
EMOJI_FALLBACK = {
    "mcx_creeper": "🟩",
    "mcx_diamond": "💎",
    "mcx_yt": "▶️",
    "mcx_pickaxe": "⛏️",
    "mcx_heart": "❤️",
    "mcx_lol": "😂",
}


def _gen_animated_emojis() -> dict:
    """Create small animated GIF emojis (64x64) using Pillow. Returns name -> bytes."""
    try:
        from PIL import Image, ImageDraw
    except Exception as e:  # Pillow not installed
        print(f"[!] Pillow not available, skipping animated emojis: {e}")
        return {}

    import io

    def frames_to_gif(frames, duration=90):
        buf = io.BytesIO()
        first, rest = frames[0], frames[1:]
        first.save(
            buf, format="GIF", save_all=True, append_images=rest,
            duration=duration, loop=0, disposal=2, optimize=False,
        )
        return buf.getvalue()

    def pixels_face(frame, size=64):
        """Pixel-art creeper face; frame 0..7, eyes blink on frames 5-6."""
        img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 15, 15], fill=(64, 190, 80, 255))
        # darker green patches for texture
        for x, y in [(1, 1), (13, 2), (2, 13), (12, 12), (7, 1)]:
            d.rectangle([x, y, x + 1, y + 1], fill=(46, 150, 62, 255))
        blink = frame in (5, 6)
        if blink:
            d.rectangle([3, 5, 5, 5], fill=(15, 30, 18, 255))
            d.rectangle([10, 5, 12, 5], fill=(15, 30, 18, 255))
        else:
            d.rectangle([3, 3, 5, 6], fill=(15, 30, 18, 255))
            d.rectangle([10, 3, 12, 6], fill=(15, 30, 18, 255))
        d.rectangle([6, 6, 9, 9], fill=(15, 30, 18, 255))
        d.rectangle([5, 8, 5, 10], fill=(15, 30, 18, 255))
        d.rectangle([10, 8, 10, 10], fill=(15, 30, 18, 255))
        d.rectangle([6, 10, 9, 11], fill=(15, 30, 18, 255))
        return img.resize((size, size), Image.NEAREST)

    def pixels_diamond(frame, size=64):
        img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        bright = frame % 4 in (0, 1)
        main = (80, 230, 240, 255) if bright else (60, 200, 220, 255)
        dark = (30, 150, 190, 255)
        # diamond silhouette
        d.polygon([(8, 1), (13, 6), (8, 15), (3, 6)], fill=main)
        d.polygon([(8, 1), (13, 6), (8, 6)], fill=(170, 250, 255, 255))
        d.line([(3, 6), (13, 6)], fill=dark)
        d.line([(8, 6), (8, 15)], fill=dark)
        # sparkle
        sx, sy = [(4, 2), (11, 3), (12, 11), (3, 10)][frame % 4]
        d.rectangle([sx, sy, sx, sy], fill=(255, 255, 255, 255))
        return img.resize((size, size), Image.NEAREST)

    def pixels_yt(frame, size=64):
        img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        pad = 2 if frame % 4 == 0 else 1
        d.rounded_rectangle([1 + pad, 3 + pad, 14 - pad, 12 - pad], radius=3, fill=(255, 30, 30, 255))
        d.polygon([(6, 5), (6, 10), (11, 7.5)], fill=(255, 255, 255, 255))
        return img.resize((size, size), Image.NEAREST)

    def pixels_pickaxe(frame, size=64):
        img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        # handle
        d.line([(10, 26), (21, 9)], fill=(150, 95, 45, 255), width=3)
        # head (arc)
        d.arc([7, 2, 28, 18], start=200, end=340, fill=(180, 190, 200, 255), width=4)
        img = img.resize((size, size), Image.NEAREST)
        angle = [(-18), (-9), 0, 9, 18, 9, 0, -9][frame % 8]
        return img.rotate(angle, resample=Image.NEAREST, expand=False)

    def pixels_heart(frame, size=64):
        img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        big = frame % 4 in (0, 1)
        c = (255, 40, 70, 255) if big else (230, 20, 55, 255)
        d.rectangle([2, 3, 6, 7], fill=c)
        d.rectangle([9, 3, 13, 7], fill=c)
        d.rectangle([2, 5, 13, 8], fill=c)
        d.rectangle([4, 9, 11, 10], fill=c)
        d.rectangle([6, 11, 9, 12], fill=c)
        d.rectangle([7, 13, 8, 13], fill=c)
        d.rectangle([3, 4, 4, 5], fill=(255, 150, 170, 255))
        return img.resize((size, size), Image.NEAREST)

    def pixels_lol(frame, size=64):
        img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        bounce = [0, -1, 0, 1][frame % 4]
        d.ellipse([1, 2 + bounce, 14, 14 + bounce], fill=(255, 205, 45, 255))
        # eyes (laughing ^ ^)
        d.line([(4, 6 + bounce), (5, 5 + bounce), (6, 6 + bounce)], fill=(50, 35, 10, 255))
        d.line([(9, 6 + bounce), (10, 5 + bounce), (11, 6 + bounce)], fill=(50, 35, 10, 255))
        # open mouth
        d.rectangle([5, 9 + bounce, 10, 11 + bounce], fill=(110, 40, 20, 255))
        d.rectangle([6, 10 + bounce, 9, 11 + bounce], fill=(255, 90, 90, 255))
        return img.resize((size, size), Image.NEAREST)

    builders = {
        "mcx_creeper": pixels_face,
        "mcx_diamond": pixels_diamond,
        "mcx_yt": pixels_yt,
        "mcx_pickaxe": pixels_pickaxe,
        "mcx_heart": pixels_heart,
        "mcx_lol": pixels_lol,
    }
    result = {}
    for name, fn in builders.items():
        frames = [fn(i) for i in range(8)]
        result[name] = frames_to_gif(frames, duration=100)
    return result


def setup_animated_emojis(api: DiscordAPI, guild_id: str) -> dict:
    """Fetch existing guild emojis and return name -> mention map (no uploads)."""
    mentions = {}
    try:
        existing = api.request("GET", f"/guilds/{guild_id}/emojis") or []
    except DiscordAPIError as e:
        print(f"[!] Could not read guild emojis: HTTP {e.status}")
        return mentions
    for e in existing:
        prefix = "a" if e.get("animated") else ""
        mentions[e["name"]] = f"<{prefix}:{e['name']}:{e['id']}>"
    print(f"[+] Loaded {len(mentions)} guild emojis")
    return mentions


def build_starter_messages(E: dict) -> list:
    """Rich starter messages using the uploaded emoji packs and Made by RockSky1 credit."""
    heart = E.get("al_heart", "❤️")
    mc_heart = E.get("mc_heart", "❤️")
    laugh = E.get("al_laugh", "😂")
    love = E.get("al_love", "🥰")
    cool = E.get("al_cool", "😎")
    cry = E.get("al_cry", "😭")
    scream = E.get("al_scream", "😱")
    skull = E.get("al_skull", "💀")
    clown = E.get("al_clown", "🤡")
    ghost = E.get("al_ghost", "👻")
    cat = E.get("al_cat", "😺")
    thumb = E.get("al_thumb", "👍")
    flex = E.get("al_flex", "💪")
    trophy = E.get("al_trophy", "🏆")
    party = E.get("al_party", "🎉")
    gift = E.get("al_gift", "🎁")
    sparkles = E.get("al_sparkles", "✨")
    dia = E.get("diamond", "💎")
    heart_rainbow = E.get("heart_rainbow", "🌈")
    pepe_dia = E.get("pepe_diamond", "")
    pepe_netherite = E.get("pepe_netherite", "")
    diamond_sword = E.get("diamond_sword", "🗡️")
    totem = E.get("totem", "🧿")
    parrot = E.get("parrot_rainbow", "")
    sheep = E.get("sheep_spin", "")
    steve_cake = E.get("steve_cake", "")
    axolotl = E.get("axolotl", "")
    bee = E.get("bee_spin", "")
    warden = E.get("warden", "")
    pikachu = E.get("pikachu_mc", "")
    steve_dance = E.get("steve_dance", "")
    steve_spam = E.get("steve_spam", "")
    frog = E.get("mc_frog", "")
    puppy = E.get("mc_dogo", "")
    icon = E.get("mc_icon", "⛏️")
    ench = E.get("pepe_ench_dia", "")
    notch = E.get("notch_apple", "")
    dance = E.get("parrot_dance", "")
    boat = E.get("pepe_boat", "")
    sleep = E.get("pepe_sleep", "")
    dib = E.get("mc_dab", "")
    dying = E.get("mc_dying", "")
    arrived = E.get("a_arrived", "✨")
    verified = E.get("a_verified", "✅")
    link_ic = E.get("a_link", "🔗")
    party_line = f"{party} {gift} {trophy} {sparkles} {heart_rainbow} {icon} {laugh} {love} {cool} {party}"

    msgs = [
        (
            "📜┃ʀᴜʟᴇꜱ",
            {
                "embeds": [
                    {
                        "title": f"📜・SERVER RULES {icon}{skull}{icon}",
                        "description": (
                            f"{icon} Welcome to the community! {heart} {laugh}\n"
                            f"{party_line}\n"
                            f"{pepe_dia} {pepe_netherite} {diamond_sword} {totem} {dia} {mc_heart} {cat} {ghost}\n\n"
                            "Please follow these rules to keep this place fun and friendly "
                            f"for everyone! {party}{sparkles}"
                        ),
                        "color": 0x2ECC71,
                        "fields": [
                            {"name": "1️⃣ Be Respectful 🤝", "value": f"No toxicity 🚫, hate speech 💢, or harassment 😠. {love}", "inline": False},
                            {"name": "2️⃣ No Spam 🚫📛", "value": f"No spam, self-promotion 📢, or advertising without staff permission 🔨. {scream}", "inline": False},
                            {"name": "3️⃣ Family-Friendly ✅", "value": f"No NSFW 🔞 or inappropriate content 🚫. {clown}", "inline": False},
                            {"name": "4️⃣ Privacy First 🔒", "value": f"No leaking personal info (doxxing) 🙅 of anyone, including the creator 🎬. {cool}", "inline": False},
                            {"name": "5️⃣ Right Channel 📂", "value": f"Keep discussions in the correct channels 💬. {thumb}", "inline": False},
                            {"name": "6️⃣ Discord ToS 📋", "value": "Follow Discord's Terms of Service ⚖️ and Community Guidelines 📖.", "inline": False},
                            {"name": "7️⃣ Listen to Staff 🛡️", "value": f"Breaking rules may result in mute 🔇, kick 👢, or ban 🔨. {skull}", "inline": False},
                        ],
                        "footer": {"text": f"⛏️ Rules may be updated anytime • {CREDIT} 🛠️"},
                    }
                ]
            },
        ),
        (
            "👋┃ᴡᴇʟᴄᴏᴍᴇ",
            {
                "embeds": [
                    {
                        "title": f"👋・WELCOME TO THE SERVER! {icon} {party}",
                        "description": (
                            f"Hey! Glad you're here {party}{sparkles} {heart}\n\n"
                            f"{party_line}\n"
                            f"{parrot} {sheep} {axolotl} {bee} {warden} {pikachu} {frog} {puppy}\n\n"
                            "Here's everything to get started 👇"
                        ),
                        "color": 0xF1C40F,
                        "fields": [
                            {"name": "📜 Rules", "value": "Read the rules in <#RULES_CHANNEL> ✅", "inline": True},
                            {"name": "📢 Announcements", "value": "Latest updates in <#ANNOUNCEMENTS_CHANNEL> 🔔", "inline": True},
                            {"name": "🎬 New Videos", "value": "Watch new videos in <#NEW_VIDEOS_CHANNEL> ▶️", "inline": True},
                            {"name": "💬 General Chat", "value": "Join the chat in <#GENERAL_CHANNEL> 🗣️", "inline": True},
                            {"name": "⛏️ Minecraft / SMP", "value": f"Share builds 🏗️, seeds 🌱 and clips 📹! {icon}", "inline": True},
                            {"name": "🔗 Socials", "value": f"Follow the creator: {YOUTUBE_URL} ▶️", "inline": True},
                        ],
                        "footer": {"text": f"{icon} See you in the next video! 🎬 • {CREDIT} ✨"},
                    }
                ]
            },
        ),
        (
            "🔗┃ꜱᴏᴄɪᴀʟꜱ",
            {
                "embeds": [
                    {
                        "title": f"🔗・FOLLOW MCXSUPERX ▶️ {arrived}",
                        "description": (
                            f"▶️ **YouTube:** {YOUTUBE_URL}\n\n"
                            f"{party} **Subscribe karo aur bell 🔔 dabao!** {sparkles} {heart_rainbow} {heart}\n"
                            f"{steve_dance} {parrot_dance} {pepe_ench_dia} {notch_apple} {heart_rainbow} {arrived} {verified} {link_ic}\n"
                            f"{steve_cake} {steve_spam} {axolotl} {bee} {pikachu} {frog} {puppy} {parrot}\n\n"
                            f"{link_ic} **Naye videos, streams aur shorts sab yahin milenge!** {cool} {party}\n"
                            "*More social links coming soon...* ⏳ {sparkles}".replace("{sparkles}", sparkles)
                        ),
                        "color": 0xE74C3C,
                        "fields": [
                            {"name": "▶️ YouTube", "value": f"[MCXSUPERX]({YOUTUBE_URL}) — subscribe & hit the bell 🔔", "inline": False},
                            {"name": "📸 Instagram", "value": "Coming soon... ⏳", "inline": True},
                            {"name": "🐦 Twitter / X", "value": "Coming soon... ⏳", "inline": True},
                        ],
                        "footer": {"text": f"{CREDIT} • ⛏️ Minecraft Content Creator"},
                    }
                ]
            },
        ),
    ]

    groups = [
        ("⛏️ Minecraft Static — Emojigg", ["mc_heart", "mc_icon", "mc_dogo", "minecraft", "mc_hardcore", "mc_deny", "mc_dab", "iron_golem"]),
        ("⚔️ Weapons & Items", ["diamond", "diamond_sword", "pepe_diamond", "pepe_netherite", "totem", "ender_pearl", "hide_pain"]),
        ("🎬 Minecraft Animated", ["steve_cake", "steve_dance", "steve_spam", "sheep_spin", "parrot_rainbow", "parrot_dance", "parrot_vibe", "pepe_boat", "pepe_sleep", "pepe_ench_dia", "pepe_ench_netherite", "notch_apple", "heart_rainbow", "axolotl", "bee_spin", "warden", "pikachu_mc", "mc_frog", "mc_dying"]),
        ("😀 Allure Pixel Emojis", ["al_laugh", "al_love", "al_cool", "al_cry", "al_scream", "al_skull", "al_clown", "al_ghost", "al_cat", "al_heart", "al_thumb", "al_flex", "al_trophy", "al_party", "al_gift", "al_sparkles"]),
    ]
    fields = []
    for title, names in groups:
        line = " ".join(E.get(n, "") for n in names).strip()
        if line:
            fields.append({"name": title, "value": line, "inline": False})
    if fields:
        msgs.append(
            (
                "🤖┃ʙᴏᴛ-ᴄᴏᴍᴍᴀɴᴅꜱ",
                {
                    "embeds": [
                        {
                            "title": "🎨・EMOJI PACK — MCXSUPERX",
                            "description": (
                                f"Server ke saare custom emojis yahan hain! {party}{sparkles}\n"
                                "Emojigg pack + Allure Emoji Pack se curated best emojis — "
                                "Minecraft static & animated + pixel emojis. ✨"
                            ),
                            "color": 0x9B59B6,
                            "fields": fields,
                            "footer": {"text": f"{CREDIT} • 🎨 Emoji Pack"},
                        }
                    ]
                },
            )
        )
    return msgs


def update_bot_profile(api: DiscordAPI):
    """Set the bot's profile bio/description with credit to RockSky1."""
    bio = (
        "🤖⛏️ MCXSUPERX Community Bot 💎\n\n"
        "🎬 Minecraft videos, streams & memes!\n"
        "⛏️ SMP • Builds 🏗️ • Seeds 🌱 • Clips 📹\n"
        "🛡️ Moderation • AutoMod • Roles • Channels\n"
        "🎉 Keeping the server safe, fun & spam-free!\n\n"
        "🔗 https://www.youtube.com/@MCxSUPERx-1M\n"
        "💚 Made by RockSky1 ✨"
    )
    try:
        api.request("PATCH", "/applications/@me", {"description": bio})
        print("[+] Bot profile bio updated (made by RockSky1)")
    except DiscordAPIError as e:
        print(f"[!] Could not update bot bio: HTTP {e.status} {e.body[:160]}")


# ---------------------------------------------------------------------------
# Discord REST client
# ---------------------------------------------------------------------------

class DiscordAPIError(RuntimeError):
    def __init__(self, status: int, body: str, method: str, path: str):
        super().__init__(f"{method} {path} -> HTTP {status}: {body}")
        self.status = status
        self.body = body


class DiscordAPI:
    def __init__(self, token: str):
        self.token = token

    def request(self, method: str, path: str, body=None):
        url = API_BASE + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(6):
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", f"Bot {self.token}")
            req.add_header("User-Agent", "SkyNox-DiscordSetup/1.0")
            if data is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", errors="replace")
                if e.code == 429:
                    try:
                        retry_after = float(json.loads(raw).get("retry_after", 1))
                    except Exception:
                        retry_after = 1.0
                    time.sleep(max(retry_after, 0.5) + 0.25)
                    continue
                raise DiscordAPIError(e.code, raw, method, path) from None
            except (urllib.error.URLError, ConnectionError, TimeoutError,
                    OSError, http.client.HTTPException) as e:
                if attempt < 5:
                    time.sleep(2)
                    continue
                raise RuntimeError(f"Network error on {method} {path}: {e}") from None
        raise RuntimeError(f"Rate limited too many times on {method} {path}")


# ---------------------------------------------------------------------------
# Setup logic
# ---------------------------------------------------------------------------

def bits_to_str(value: int) -> str:
    return str(value)


def merge_overwrites(parent: dict, child: dict) -> dict:
    """Merge category overwrites with channel overwrites (bitwise allow/deny)."""
    result = {}
    for key in set(parent) | set(child):
        p = parent.get(key, {})
        c = child.get(key, {})
        allow = P(*p.get("allow", [])) | P(*c.get("allow", []))
        deny = P(*p.get("deny", [])) | P(*c.get("deny", []))
        allow &= ~deny
        if allow or deny:
            result[key] = {"allow": allow, "deny": deny}
    return result


def resolve_read_only(channel_overwrites: dict) -> dict:
    """Apply read-only rules on top of existing overwrites."""
    merged = dict(channel_overwrites)
    ev = dict(merged.get("everyone", {"allow": 0, "deny": 0}))
    ev["deny"] = ev.get("deny", 0) | P(*READ_ONLY_DENY)
    ev["allow"] = ev.get("allow", 0) & ~ev["deny"]
    merged["everyone"] = ev
    for key in POSTERS:
        cur = dict(merged.get(key, {"allow": 0, "deny": 0}))
        cur["allow"] = cur.get("allow", 0) | P(
            "VIEW_CHANNEL", "SEND_MESSAGES", "CREATE_PUBLIC_THREADS",
            "SEND_MESSAGES_IN_THREADS", "EMBED_LINKS", "ATTACH_FILES",
        )
        cur["deny"] = cur.get("deny", 0) & ~cur["allow"]
        merged[key] = cur
    return merged


MUTED_ALLOW = P("VIEW_CHANNEL", "READ_MESSAGE_HISTORY", "CONNECT")
MUTED_DENY = P(
    "SEND_MESSAGES", "SEND_MESSAGES_IN_THREADS", "CREATE_PUBLIC_THREADS",
    "CREATE_PRIVATE_THREADS", "ADD_REACTIONS", "SPEAK", "STREAM",
    "USE_SOUNDBOARD", "SEND_VOICE_MESSAGES", "SEND_POLLS",
    "USE_EMBEDDED_ACTIVITIES", "REQUEST_TO_SPEAK",
)


def build_channel_overwrites(category_overwrites: dict, channel: dict, role_ids: dict, guild_id: str) -> list:
    channel_ow = dict(channel.get("extra_overwrites", {}))
    merged = merge_overwrites(category_overwrites, channel_ow)
    if channel.get("read_only"):
        merged = resolve_read_only(merged)
    # The Muted role must explicitly deny sending/speaking in every channel
    # (role permission bits alone cannot deny @everyone's allowed permissions).
    muted = dict(merged.get("muted", {"allow": 0, "deny": 0}))
    muted["allow"] = muted.get("allow", 0) | MUTED_ALLOW
    muted["deny"] = muted.get("deny", 0) | MUTED_DENY
    muted["allow"] &= ~muted["deny"]
    merged["muted"] = muted
    payload = []
    for key, perms in merged.items():
        role_id = guild_id if key == "everyone" else role_ids.get(key)
        if not role_id:
            continue
        payload.append(
            {
                "id": role_id,
                "type": 0,
                "allow": bits_to_str(perms["allow"]),
                "deny": bits_to_str(perms["deny"]),
            }
        )
    return payload


def print_plan(server_name: str):
    print(f"Server name: {server_name}")
    print(f"\nRoles ({len(ROLES)} + @everyone):")
    for r in ROLES:
        print(f"  - {r['name']} (color #{r['color']:06X})")
    print(f"\nCategories & channels:")
    for cat in CATEGORIES:
        print(f"  [{cat['name']}]")
        for ch in cat["channels"]:
            kind = {0: "text", 2: "voice", 5: "announcement", 15: "forum"}.get(ch["type"], str(ch["type"]))
            ro = " (read-only)" if ch.get("read_only") else ""
            print(f"      #{ch['name']} [{kind}]{ro}")
    print("\nStarter messages: #rules, #welcome, #socials (with 40+ emojis + animated GIF emojis)")


def setup_automod(api: DiscordAPI, guild_id: str, role_ids: dict, channel_ids: dict):
    """Create AutoMod rules against spam, mention spam, bad words and links."""
    try:
        existing = api.request("GET", f"/guilds/{guild_id}/auto-moderation/rules") or []
    except DiscordAPIError as e:
        print(f"[!] Could not read AutoMod rules: HTTP {e.status}")
        return
    existing_names = {r["name"] for r in existing}

    exempt_roles = [role_ids[k] for k in ("owner", "admin", "moderator", "content") if k in role_ids]
    exempt_channels = [
        cid for name, cid in channel_ids.items()
        if any(
            ch["name"] == name and ch.get("read_only")
            for cat in CATEGORIES for ch in cat["channels"]
        )
    ]
    mod_logs_id = channel_ids.get("🚨┃ᴍᴏᴅ-ʟᴏɢꜱ")

    rules = [
        {
            "name": "Spam Filter",
            "event_type": 1,
            "trigger_type": 3,  # SPAM
            "actions": [
                {"type": 1},  # block message (timeout not allowed for spam trigger)
            ],
            "enabled": True,
            "exempt_roles": exempt_roles,
            "exempt_channels": exempt_channels,
        },
        {
            "name": "Mention Spam",
            "event_type": 1,
            "trigger_type": 5,  # MENTION_SPAM
            "trigger_metadata": {"mention_total_limit": 5, "mention_raid_protection": True},
            "actions": [
                {"type": 1},
                {"type": 3, "metadata": {"duration_seconds": 600}},
            ],
            "enabled": True,
            "exempt_roles": exempt_roles,
            "exempt_channels": exempt_channels,
        },
        {
            "name": "Bad Words Filter",
            "event_type": 1,
            "trigger_type": 1,  # KEYWORD
            "trigger_metadata": {
                "presets": [1, 2, 3],  # profanity, sexual content, slurs
            },
            "actions": [
                {"type": 1},
                {"type": 3, "metadata": {"duration_seconds": 300}},
            ],
            "enabled": True,
            "exempt_roles": exempt_roles,
            "exempt_channels": exempt_channels,
        },
        {
            "name": "Block Spam Links",
            "event_type": 1,
            "trigger_type": 1,  # KEYWORD
            "trigger_metadata": {
                "keyword_filter": ["http://", "https://", "discord.gg/", "t.me/", "bit.ly"],
                "allow_list": ["youtube.com", "youtu.be"],
            },
            "actions": [
                {"type": 1},
                {"type": 3, "metadata": {"duration_seconds": 300}},
            ],
            "enabled": True,
            "exempt_roles": exempt_roles,
            "exempt_channels": exempt_channels,
        },
    ]
    if mod_logs_id:
        # Alert staff in #mod-logs when keyword rules trigger (not supported for spam triggers).
        for rule in rules:
            if rule["trigger_type"] == 1:
                rule["actions"].append({"type": 2, "metadata": {"channel_id": mod_logs_id}})

    for rule in rules:
        if rule["name"] in existing_names:
            print(f"[=] AutoMod rule exists: {rule['name']}")
            continue
        try:
            api.request("POST", f"/guilds/{guild_id}/auto-moderation/rules", rule)
            print(f"[+] AutoMod rule created: {rule['name']}")
        except DiscordAPIError as e:
            print(f"[!] AutoMod rule '{rule['name']}' failed: HTTP {e.status} {e.body[:200]}")


def setup_server(api: DiscordAPI, server_name: str, icon_path: str | None, guild_id: str | None = None):
    # 1. Verify token
    me = api.request("GET", "/users/@me")
    print(f"[+] Logged in as {me.get('username')}#{me.get('discriminator')} ({me.get('id')})")

    # 2. Find / create the guild
    if not guild_id:
        try:
            guilds = api.request("GET", "/users/@me/guilds") or []
        except DiscordAPIError:
            guilds = []
        if len(guilds) == 1:
            guild_id = guilds[0]["id"]
            print(f"[+] Using the server the bot is already in: {guilds[0]['name']} ({guild_id})")
        elif len(guilds) > 1:
            print("ERROR: The bot is in multiple servers. Pass --guild-id to choose one:", file=sys.stderr)
            for g in guilds:
                print(f"  - {g['name']}  ({g['id']})", file=sys.stderr)
            raise SystemExit(1)

    if guild_id:
        guild = api.request("GET", f"/guilds/{guild_id}")
        server_name = guild.get("name") or server_name
        print(f"[+] Configuring existing server: {server_name} ({guild_id})")
    else:
        guild_body = {"name": server_name}
        if icon_path:
            mime, _ = mimetypes.guess_type(icon_path)
            if mime not in ("image/png", "image/jpeg"):
                raise SystemExit("Icon must be a .png or .jpg file")
            with open(icon_path, "rb") as f:
                encoded = base64.b64encode(f.read()).decode("ascii")
            guild_body["icon"] = f"data:{mime};base64,{encoded}"

        print(f"[+] Creating server: {server_name}")
        try:
            guild = api.request("POST", "/guilds", guild_body)
        except DiscordAPIError as e:
            if e.status == 400 and "20001" in e.body:
                app_id = me["id"]
                invite_url = (
                    f"https://discord.com/oauth2/authorize?client_id={app_id}"
                    "&scope=bot&permissions=8"
                )
                print("\n[!] Discord no longer allows bots to create new servers.", file=sys.stderr)
                print("    Do this instead:", file=sys.stderr)
                print("    1. Open Discord app -> + (Add a Server) -> 'Create My Own' -> 'For me and my friends'.", file=sys.stderr)
                print("    2. Invite this bot to that server (Administrator permission):", file=sys.stderr)
                print(f"       {invite_url}", file=sys.stderr)
                print("    3. Re-run this script (it will auto-detect the server).", file=sys.stderr)
                raise SystemExit(1) from None
            raise
        guild_id = guild["id"]
        print(f"[+] Server created! ID: {guild_id}")

    # 3. Configure @everyone role
    api.request(
        "PATCH",
        f"/guilds/{guild_id}/roles/{guild_id}",
        {"permissions": bits_to_str(EVERYONE_BASE)},
    )
    print("[+] Configured @everyone permissions")

    # 3b. Harden server settings (anti-raid / anti-spam basics)
    try:
        api.request(
            "PATCH",
            f"/guilds/{guild_id}",
            {
                "verification_level": 2,        # account at least 5 minutes old
                "explicit_content_filter": 2,   # scan all members
                "default_message_notifications": 1,  # mentions only by default
            },
        )
        print("[+] Server security settings updated (verification: Medium, content filter: All)")
    except DiscordAPIError as e:
        print(f"[!] Could not update guild security settings: HTTP {e.status}")

    # 4. Create (or reuse) roles — safe to re-run
    existing_roles = {
        r["name"]: r["id"] for r in api.request("GET", f"/guilds/{guild_id}/roles")
        if r["id"] != guild_id
    }
    role_ids = {}
    for role in ROLES:
        allow = P(*role.get("allow", []))
        deny = P(*role.get("deny", []))
        payload = {
            "name": role["name"],
            "color": role["color"],
            "hoist": role.get("hoist", False),
            "mentionable": role.get("mentionable", False),
            "permissions": bits_to_str(allow & ~deny),
        }
        if role["name"] in existing_roles:
            rid = existing_roles[role["name"]]
            api.request("PATCH", f"/guilds/{guild_id}/roles/{rid}", payload)
            role_ids[role["key"]] = rid
            print(f"[=] Role updated: {role['name']}")
        else:
            created = api.request("POST", f"/guilds/{guild_id}/roles", payload)
            role_ids[role["key"]] = created["id"]
            print(f"[+] Role created: {role['name']}")

    # 5. Create (or reuse) categories and channels — safe to re-run
    existing_channels = api.request("GET", f"/guilds/{guild_id}/channels") or []
    by_name_type = {(c["name"], c["type"]): c["id"] for c in existing_channels}
    channel_ids = {}
    for cat in CATEGORIES:
        cat_ow = build_channel_overwrites(cat.get("overwrites", {}), {}, role_ids, guild_id)
        existing_cat_id = by_name_type.get((cat["name"], 4))
        if existing_cat_id:
            category = {"id": existing_cat_id}
            api.request(
                "PATCH",
                f"/channels/{existing_cat_id}",
                {"permission_overwrites": cat_ow},
            )
            print(f"[=] Category exists: {cat['name']}")
        else:
            category = api.request(
                "POST",
                f"/guilds/{guild_id}/channels",
                {
                    "name": cat["name"],
                    "type": 4,
                    "permission_overwrites": cat_ow,
                },
            )
            print(f"[+] Category created: {cat['name']}")
        for ch in cat["channels"]:
            payload = {
                "name": ch["name"],
                "type": ch["type"],
                "parent_id": category["id"],
                "permission_overwrites": build_channel_overwrites(
                    cat.get("overwrites", {}), ch, role_ids, guild_id
                ),
            }
            if ch["type"] == 2:
                payload["bitrate"] = 64000
                payload["user_limit"] = 0
            if ch.get("slowmode"):
                payload["rate_limit_per_user"] = ch["slowmode"]
            existing_ch_id = by_name_type.get((ch["name"], ch["type"]))
            if existing_ch_id:
                api.request("PATCH", f"/channels/{existing_ch_id}", payload)
                channel_ids[ch["name"]] = existing_ch_id
                print(f"    [=] Channel exists: {ch['name']}")
            else:
                created = api.request("POST", f"/guilds/{guild_id}/channels", payload)
                channel_ids[ch["name"]] = created["id"]
                print(f"    [+] Channel created: {ch['name']}")

    # 5b. Upload animated GIF emojis + update bot profile bio
    emoji_mentions = setup_animated_emojis(api, guild_id)
    update_bot_profile(api)

    # 6. Post or update starter messages (bots have access as guild owner / admin)
    starter_messages = build_starter_messages(emoji_mentions)
    placeholders = {
        "RULES_CHANNEL": "📜┃ʀᴜʟᴇꜱ",
        "ANNOUNCEMENTS_CHANNEL": "📢┃ᴀɴɴᴏᴜɴᴄᴇᴍᴇɴᴛꜱ",
        "GENERAL_CHANNEL": "💬┃ɢᴇɴᴇʀᴀʟ",
        "NEW_VIDEOS_CHANNEL": "🎬┃ɴᴇᴡ-ᴠɪᴅᴇᴏꜱ",
    }
    for channel_name, message in starter_messages:
        cid = channel_ids.get(channel_name)
        if not cid:
            continue
        # Resolve <#PLACEHOLDER> channel mentions to real channel IDs.
        raw = json.dumps(message)
        for placeholder, target_name in placeholders.items():
            target_id = channel_ids.get(target_name, "")
            raw = raw.replace(f"<#{placeholder}>", f"<#{target_id}>")
        payload = json.loads(raw)
        try:
            recent = api.request("GET", f"/channels/{cid}/messages?limit=25") or []
            bot_msgs = [
                m for m in recent
                if (m.get("author") or {}).get("id") == me["id"] and m.get("embeds")
            ]
            if bot_msgs:
                mid = bot_msgs[0]["id"]
                api.request("PATCH", f"/channels/{cid}/messages/{mid}", payload)
                print(f"[=] Starter message updated in #{channel_name}")
            else:
                api.request("POST", f"/channels/{cid}/messages", payload)
                print(f"[+] Posted starter message in #{channel_name}")
        except DiscordAPIError as e:
            print(f"[!] Could not send in #{channel_name}: HTTP {e.status} {e.body[:160]}")

    # 6b. Set up AutoMod (anti-spam, bad words, links)
    setup_automod(api, guild_id, role_ids, channel_ids)

    # 7. Set role ordering (highest first)
    # Discord only lets the bot manage roles below its own managed role, so move
    # the bot's managed role to the top first, then arrange the rest below it.
    position_map = {
        "owner": 8,
        "admin": 7,
        "moderator": 6,
        "content": 5,
        "vip": 4,
        "member": 3,
        "bot": 2,
        "muted": 1,
    }
    try:
        all_roles = api.request("GET", f"/guilds/{guild_id}/roles") or []
        managed = next((r for r in all_roles if r.get("managed") and r["id"] != guild_id), None)
        if managed:
            api.request("PATCH", f"/guilds/{guild_id}/roles", [{"id": managed["id"], "position": 9}])
        api.request(
            "PATCH",
            f"/guilds/{guild_id}/roles",
            [{"id": role_ids[k], "position": v} for k, v in position_map.items() if k in role_ids],
        )
        print("[+] Role positions updated")
    except DiscordAPIError as e:
        print(f"[!] Could not reorder roles (not critical): HTTP {e.status}")

    # 8. Create an invite to the first public text channel
    invite_url = None
    try:
        first_text_id = next(
            cid for name, cid in channel_ids.items()
            if any(ch["name"] == name and ch["type"] == 0 and not ch.get("read_only")
                   for cat in CATEGORIES for ch in cat["channels"])
        )
        invite = api.request(
            "POST",
            f"/channels/{first_text_id}/invites",
            {"max_age": 0, "max_uses": 0, "unique": False},
        )
        invite_url = f"https://discord.gg/{invite['code']}"
        print(f"[+] Invite created: {invite_url}")
    except Exception as e:
        print(f"[!] Could not create invite: {e}")

    print("\n============================================================")
    print(" DONE! Your server is ready.")
    print(f" Server: {server_name}")
    print(f" Guild ID: {guild_id}")
    if invite_url:
        print(f" Invite: {invite_url}")
    print(" Next steps:")
    print("   1. Assign yourself the ✦ ┃ ᴏᴡɴᴇʀ role (Server Settings -> Roles).")
    print("   2. Edit #🔗┃ꜱᴏᴄɪᴀʟꜱ and replace the placeholder links.")
    print("   3. Give your friends the ⛏️ ┃ ᴍᴇᴍʙᴇʀ role and remove the bot when done.")
    print("============================================================")


def main():
    parser = argparse.ArgumentParser(description="Create a Minecraft YouTuber Discord server with a bot.")
    parser.add_argument("--name", default="Minecraft with YouTuber", help="Server name")
    parser.add_argument("--icon", default=None, help="Path to server icon (.png/.jpg)")
    parser.add_argument("--token", default=os.environ.get("DISCORD_BOT_TOKEN", ""), help="Bot token")
    parser.add_argument("--guild-id", default=None, help="Existing server ID to configure (skips auto-detect)")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan without calling the API")
    args = parser.parse_args()

    if args.dry_run:
        print_plan(args.name)
        return

    token = args.token.strip()
    if not token:
        print("ERROR: Bot token required.", file=sys.stderr)
        print("Set it with:  export DISCORD_BOT_TOKEN=\"your-token\"", file=sys.stderr)
        print("or pass:      --token \"your-token\"", file=sys.stderr)
        sys.exit(1)

    api = DiscordAPI(token)
    try:
        setup_server(api, args.name, args.icon, args.guild_id)
    except DiscordAPIError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        if e.status == 401:
            print("Hint: The bot token is invalid or has been reset.", file=sys.stderr)
        elif e.status == 403:
            print(
                "Hint: The bot is not allowed to do this. POST /guilds only works "
                "for bots in fewer than 10 servers.",
                file=sys.stderr,
            )
        sys.exit(1)


if __name__ == "__main__":
    main()
