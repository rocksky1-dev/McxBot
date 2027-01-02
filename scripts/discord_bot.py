#!/usr/bin/env python3
"""
MCXSUPERX Discord bot — emoji manager + automod + auto role sync.

Slash commands (registered to the guild):
  /emojis list                            -> show all custom emojis
  /emojis add all|static|animated|allure  -> upload curated emoji packs
  /automod on|off|status|reset            -> abuse monitor (default ON; 5m -> 10m -> 1 day)
  /roles sync                             -> give Member role to everyone missing it
  /roles info                             -> role styling overview

Run:
  DISCORD_BOT_TOKEN="..." python3 scripts/discord_bot.py

Full AutoMod (abuse/spam auto-mute) needs these two privileged intents enabled at:
  https://discord.com/developers/applications/1588077382986633358/bot
  -> Privileged Gateway Intents -> Message Content Intent ON + Server Members Intent ON
Without them the bot still runs in LIMITED mode (slash commands + REST role sync).
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from typing import Optional

import discord
from discord import app_commands

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from discord_server_setup import DiscordAPI  # noqa: E402
from mcx_ai import (  # noqa: E402
    AIError,
    MCX_HANDLE,
    PUBLIC_TOOL_NAMES,
    OWNER_ID as AI_OWNER_ID,
    ROCK_HANDLE,
    TOP_OWNER_HANDLES,
    YOUTUBE_STREAMS,
    YOUTUBE_URL,
    YOUTUBE_VIDEOS,
    ai_configured,
    ai_model_name,
    chat_completion,
    clean_final_reply,
    analyze_messages_for_moderation,
    compact as ai_compact,
    extract_id,
    is_top_owner,
    run_agent,
    run_chat,
)
import discord_upload_emoji_packs as pack  # noqa: E402
from music_player import MusicPlayer, register_music_commands  # noqa: E402

GUILD_ID = int(os.environ.get("DISCORD_GUILD_ID", "1588073372632350734"))
TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
STATE_FILE = os.path.join(os.path.expanduser("~"), ".skynox_automod_state.json")

MEMBER_ROLE_NAMES = ["⛏️ ┃ ᴍᴇᴍʙᴇʀ", "⛏️ Member"]
MODLOG_CHANNEL_HINTS = ["ᴍᴏᴅ-ʟᴏɢꜱ", "mod-logs"]

ABUSE_WORDS = [
    "madarchod", "madrchod", "madarchood", "bhosdi", "bhosdike", "bhosda", "bhosd",
    "behenchod", "bhenchod", "behcnod", "behen ke lode", "bhen ke lode",
    "bsdk", "bkl", "chutiya", "chutiye", "chutya", "chodu", "chod", "chud",
    "gandu", "gaandu", "gandwe", "harami", "haramkhor", "haramzade",
    "kutta", "kutte", "kutti", "kuttya", "kutiya", "kuttia",
    "randi", "randwa", "raand", "lund", "lauda", "lodu", "lawda", "lawde",
    "jhatu", "kamina", "kamine", "saala", "sala", "bhadwa", "bhadwe",
    "terimaa", "teribaap", "maachod", "kanjar", "kanjari",
    "fuck", "fucking", "fucker", "motherfucker", "bitch", "bitches",
    "asshole", "bastard", "shit", "bullshit", "nigga", "nigger", "slut",
    "whore", "rape", "rapist", "porn", "xxx", "nudes", "sex",
    "dick", "cock", "pussy", "cunt", "twat", "faggot", "retard", "bc",
]
ABUSE_PATTERN = re.compile(
    r"(?<![a-z])(" + "|".join(re.escape(w) for w in ABUSE_WORDS) + r")(?![a-z])"
)
SEVERE_ABUSE_PATTERN = re.compile(
    r"(?<![a-z])(kill yourself|kys|go die|go kill yourself|"
    r"teri maa|teri ma|teri behen|teri behan|maa ki|ma ki|behen ki|behan ki|"
    r"rape|rapist|child porn|nudes?|doxx?|motherfucker|nigga|nigger|faggot)"
    r"(?![a-z])"
)
LEET_MAP = str.maketrans({
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t",
    "@": "a", "$": "s", "!": "i", "|": "i", "+": "t",
})

MUTE_STEPS = [
    (1, 0, "Warning"),
    (2, 5 * 60, "5 minutes"),
    (3, 10 * 60, "10 minutes"),
    (4, 30 * 60, "30 minutes"),
    (5, 24 * 60 * 60, "1 day"),
]
FLOOD_WINDOW = 6.0
FLOOD_LIMIT = 7
DUP_WINDOW = 30.0
DUP_LIMIT = 3
# Strikes stay active across timeouts and bot restarts. They only decay after
# a full 24h clean streak, not immediately after a timeout or at midnight.
VIOLATION_RESET = 24 * 60 * 60
IST_TZ = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_dup_times: dict[int, deque] = defaultdict(deque)

LIMITED = False
STATE = {}
_message_times: dict[int, deque] = defaultdict(deque)


def _api() -> DiscordAPI:
    return DiscordAPI(TOKEN)


def load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    data.setdefault("enabled", True)
    data.setdefault("violations", {})
    return data


_STATE_DIRTY = False


def save_state(state: dict) -> None:
    global _STATE_DIRTY
    try:
        state["_saved_at"] = time.time()
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        _STATE_DIRTY = True
    except Exception as e:
        print(f"[!] state save failed: {e}", flush=True)


def _find_channel(guild: discord.Guild, hints):
    for ch in guild.text_channels:
        lname = ch.name.lower()
        for h in hints:
            if h.lower() in lname:
                return ch
    return None


def _member_role(guild: discord.Guild):
    for r in guild.roles:
        if r.name in MEMBER_ROLE_NAMES:
            return r
    for r in guild.roles:
        if "ᴍᴇᴍʙᴇʀ" in r.name or r.name.lower().endswith("member"):
            return r
    return None


def _is_staff(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_messages or member.id == member.guild.owner_id


def _next_mute(count: int):
    for threshold, seconds, label in MUTE_STEPS:
        if count <= threshold:
            return seconds, label
    return MUTE_STEPS[-1][1], MUTE_STEPS[-1][2]


def _violation_day() -> str:
    """Legacy helper kept for old saved records; strikes now roll on clean time."""
    return datetime.datetime.now(IST_TZ).strftime("%Y-%m-%d")


def _violation_record(uid: str) -> dict:
    viols = STATE.setdefault("violations", {})
    rec = viols.get(uid)
    if not isinstance(rec, dict):
        rec = {"count": 0, "last": 0}
    now = time.time()
    last = float(rec.get("last") or 0)
    if last and now - last > VIOLATION_RESET:
        rec = {"count": 0, "last": 0, "history": []}
    rec.pop("day", None)
    if not isinstance(rec.get("history"), list):
        rec["history"] = []
    viols[uid] = rec
    return rec


def _abuse_hit(content: str):
    """Return (matched_word, severity) for abuse or severe abuse in content."""
    raw = (content or "").lower().translate(LEET_MAP)
    norm = re.sub(r"(.)\1{2,}", r"\1", raw)
    severe = SEVERE_ABUSE_PATTERN.search(raw) or SEVERE_ABUSE_PATTERN.search(norm)
    if severe:
        return severe.group(0), "high"
    hit = ABUSE_PATTERN.search(raw) or ABUSE_PATTERN.search(norm)
    if hit:
        word = hit.group(0)
        return word, ("high" if word in {"rape", "rapist", "nudes", "porn", "xxx", "motherfucker", "nigga", "nigger", "faggot"} else "normal")
    return None


def _is_duplicate_spam(message: discord.Message) -> bool:
    text = re.sub(r"\s+", " ", (message.content or "").strip().lower())
    if len(text) < 4:
        return False
    now = time.time()
    dq = _dup_times[message.author.id]
    dq.append((now, text))
    while dq and now - dq[0][0] > DUP_WINDOW:
        dq.popleft()
    same = sum(1 for _, t in dq if t == text)
    return same >= DUP_LIMIT



def _mod_alert_embed(
    guild,
    *,
    title: str,
    color: int,
    member,
    reason: str,
    action: str,
    channel=None,
    proof: str = "",
    jump_url: str = "",
    severity: str = "",
    attachments=None,
):
    """Compact professional moderation alert (used in logs + owner DMs)."""
    name = getattr(member, "name", None) or str(member or "Unknown")
    uid = getattr(member, "id", "")
    mention = getattr(member, "mention", f"<@{uid}>" if uid else f"`{name}`")
    avatar = getattr(member, "display_avatar", None)
    avatar_url = avatar.url if avatar is not None else None

    title_parts = [title]
    if severity:
        title_parts.append(f"({severity.upper()})")
    emb = discord.Embed(
        title=" ".join(title_parts),
        color=color,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    if avatar_url:
        emb.set_author(name=f"{name} • {uid}", icon_url=avatar_url)
        emb.set_thumbnail(url=avatar_url)
    else:
        emb.set_author(name=f"{name} • {uid}")

    emb.add_field(name="User", value=f"{mention} (`{name}`)", inline=True)
    if channel is not None:
        ch_txt = getattr(channel, "mention", f"`{channel}`")
        emb.add_field(name="Channel", value=ch_txt, inline=True)
    emb.add_field(name="Action", value=action or "—", inline=True)
    emb.add_field(name="Reason", value=(reason or "—")[:500], inline=False)

    if proof:
        clean = proof.strip()
        if len(clean) > 280:
            clean = clean[:280] + "…"
        emb.add_field(name="Proof", value=f"```{clean.replace('```', '` ` `')}```", inline=False)
    if attachments:
        links = [f"[file {i + 1}]({u})" for i, u in enumerate(list(attachments)[:3])]
        emb.add_field(name="Attachments", value=" • ".join(links), inline=False)
    if jump_url:
        emb.add_field(name="Jump", value=f"[Open Message]({jump_url})", inline=False)

    footer_extra = f"#{channel.name}" if getattr(channel, "name", None) else ""
    emb.set_footer(text=_clean_footer(guild, footer_extra) if guild else "McxBot AI • Powered By RockSky1")
    return emb


async def _modlog(guild: discord.Guild, embed: discord.Embed):
    ch = _find_channel(guild, MODLOG_CHANNEL_HINTS)
    if ch:
        try:
            await ch.send(embed=embed)
        except Exception:
            pass


def _public_mod_notice_embed(guild, member, *, reason: str, label: str, count: int,
                             is_warning: bool, source: str = "AutoMod",
                             deleted: bool = True) -> discord.Embed:
    if is_warning:
        title = "AutoMod • Warning"
        color = 0xF59E0B
        desc = (
            f"{member.mention} — **Warning issued**\n\n"
            f"**Reason:** {reason}\n"
            f"**Strike:** #{count}\n"
            f"**Action:** Message deleted • Next violation will mute you."
        )
    else:
        title = "AutoMod • Timeout"
        color = 0xE74C3C
        desc = (
            f"{member.mention} has been **muted for {label}**.\n\n"
            f"**Reason:** {reason}\n"
            f"**Strike:** #{count}\n"
            f"**Action:** {'Message deleted • ' if deleted else ''}Timeout applied"
        )
    emb = discord.Embed(
        title=title,
        description=desc,
        color=color,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_footer(text=_clean_footer(guild, source) if guild else f"McxBot AI • Powered By RockSky1")
    return emb


async def _delete_notice_later(msg, delay: float = 45.0):
    await asyncio.sleep(delay)
    try:
        await msg.delete()
    except Exception:
        pass


async def _send_public_mod_notice(channel, guild, member, *, reason: str, label: str,
                                  count: int, is_warning: bool, source: str = "AutoMod",
                                  deleted: bool = True, delay: float = 45.0):
    if channel is None:
        return None
    emb = _public_mod_notice_embed(
        guild, member, reason=reason, label=label, count=count,
        is_warning=is_warning, source=source, deleted=deleted,
    )
    try:
        note = await channel.send(
            embed=emb,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        asyncio.create_task(_delete_notice_later(note, delay))
        return note
    except Exception as e:
        print(f"[!] public mod notice failed: {e}", flush=True)
        return None


async def _apply_violation(message: discord.Message, reason: str, *,
                           severity: str = "normal", source: str = "AutoMod",
                           proof: str | None = None):
    member = message.author
    if not isinstance(member, discord.Member) or member.bot:
        return None
    # Staff and owners are exempt from AutoMod deletion/timeouts.
    if _is_staff(member) or _is_ai_staff(member):
        return None
    now = time.time()
    uid = str(member.id)
    STATE.setdefault("violations", {})
    rec = _violation_record(uid)
    rec["count"] = int(rec.get("count", 0)) + 1
    # Severe abuse always starts at least at the 5-minute timeout tier.
    if severity == "high" and rec["count"] < 2:
        rec["count"] = 2
    rec["last"] = now
    rec["last_reason"] = reason
    rec["last_content"] = (proof if proof is not None else (message.content or ""))[:500]
    rec["last_channel"] = str(getattr(message.channel, "id", ""))
    rec["last_message"] = str(getattr(message, "id", ""))
    rec["last_source"] = source
    rec["severity"] = severity
    rec.setdefault("history", []).append({
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "reason": reason,
        "content": (proof if proof is not None else (message.content or ""))[:300],
        "severity": severity,
        "source": source,
        "channel": str(getattr(message.channel, "id", "")),
        "message": str(getattr(message, "id", "")),
    })
    if len(rec["history"]) > 12:
        del rec["history"][:-12]
    STATE["violations"][uid] = rec
    save_state(STATE)

    seconds, label = _next_mute(rec["count"])
    is_warning = seconds <= 0

    # Always delete the offending message first.
    deleted = False
    try:
        await message.delete()
        deleted = True
    except Exception:
        pass

    if not is_warning:
        until = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
        try:
            await member.timeout(until, reason=f"{source}: {reason} (violation #{rec['count']})")
        except Exception as e:
            print(f"[!] timeout failed for {member}: {e}", flush=True)

    action_txt = (
        f"Warning (no mute) • Violation #{rec['count']}"
        if is_warning
        else f"Timeout {label} • Violation #{rec['count']}"
    )
    embed = _mod_alert_embed(
        message.guild,
        title=f"{source} Warning" if is_warning else f"{source} Action",
        color=0xF59E0B if is_warning else 0xE74C3C,
        member=member,
        reason=reason,
        action=action_txt,
        channel=message.channel,
        proof=rec.get("last_content") or "(attachment only)",
        jump_url=getattr(message, "jump_url", ""),
        attachments=[a.url for a in (message.attachments or [])][:3],
        severity="high" if severity == "high" else "",
    )
    await _modlog(message.guild, embed)

    await _send_public_mod_notice(
        message.channel, message.guild, member,
        reason=reason, label=label, count=rec["count"],
        is_warning=is_warning, source=source, deleted=deleted,
    )
    return seconds, label, rec["count"]

def rest_sync_member_roles() -> int:
    """Role sync via REST (works even without Server Members intent)."""
    api = _api()
    roles = api.request("GET", f"/guilds/{GUILD_ID}/roles") or []
    role = None
    for r in roles:
        if r["name"] in MEMBER_ROLE_NAMES:
            role = r
            break
    if role is None:
        for r in roles:
            if "ᴍᴇᴍʙᴇʀ" in r["name"] or r["name"].lower().endswith("member"):
                role = r
                break
    if role is None:
        return -1
    try:
        members = api.request("GET", f"/guilds/{GUILD_ID}/members?limit=1000") or []
    except Exception as e:
        print(f"[!] Cannot list members without Server Members intent: {e}", flush=True)
        return -2
    added = 0
    for m in members:
        if (m.get("user") or {}).get("bot"):
            continue
        if role["id"] in (m.get("roles") or []):
            continue
        try:
            api.request(
                "PUT", f"/guilds/{GUILD_ID}/members/{m['user']['id']}/roles/{role['id']}"
            )
            added += 1
            time.sleep(0.2)
        except Exception as e:
            print(f"[!] rest role sync failed: {e}", flush=True)
    return added


async def sync_member_roles(guild: discord.Guild) -> int:
    role = _member_role(guild)
    if not role:
        return -1
    added = 0
    for member in guild.members:
        if member.bot or role in member.roles:
            continue
        try:
            await member.add_roles(role, reason="Auto Role Sync")
            added += 1
            await asyncio.sleep(0.25)
        except Exception as e:
            print(f"[!] role sync failed for {member}: {e}", flush=True)
    return added


# ---------------------------------------------------------------------------
# Slash command groups
# ---------------------------------------------------------------------------

class EmojiGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="emojis", description="Server emoji pack manage karo")

    @app_commands.command(name="list", description="Server ke saare custom emojis list karo")
    async def list_emojis(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            emojis = await asyncio.to_thread(
                _api().request, "GET", f"/guilds/{GUILD_ID}/emojis"
            )
        except Exception as e:
            await interaction.followup.send(f"❌ Emojis fetch nahi ho paye: {e}", ephemeral=True)
            return
        emojis = emojis or []
        animated = [e for e in emojis if e.get("animated")]
        static = [e for e in emojis if not e.get("animated")]
        if not emojis:
            await interaction.followup.send(
                "📭 Server mein abhi koi custom emoji nahi hai.\nUse karo: `/emojis add all`",
                ephemeral=True,
            )
            return

        def fmt(items):
            return " ".join(f"<{'a' if e.get('animated') else ''}:{e['name']}:{e['id']}>" for e in items)

        embed = discord.Embed(
            title="🎨 MCXSUPERX Emoji Pack",
            description=f"**Total:** {len(emojis)}/50 • **Animated:** {len(animated)} • **Static:** {len(static)}",
            color=0x9B59B6,
        )
        chunks = [animated[i:i + 20] for i in range(0, len(animated), 20)]
        for idx, ch in enumerate(chunks[:4]):
            embed.add_field(
                name=("✨ Animated" if idx == 0 else f"✨ Animated #{idx + 1}"),
                value=fmt(ch),
                inline=False,
            )
        if static:
            names = " ".join(f"`{e['name']}`" for e in static)
            if len(names) > 1024:
                names = names[:1020] + "…"
            embed.add_field(name="🖼️ Static", value=names, inline=False)
        embed.set_footer(text="Made by RockSky1 • /emojis add all")
        await interaction.followup.send(embed=embed, ephemeral=True)


class AddGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="add", description="Emoji pack add karo (existing skip honge)")

    async def _run_add(self, interaction: discord.Interaction, kinds, allure, label):
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(
            f"⏳ **{label}** add ho rahe hain... (existing skip, rate limit aaye to wait karega)",
            ephemeral=True,
        )
        try:
            result = await asyncio.to_thread(
                pack.upload_pack, _api(), str(GUILD_ID), kinds, allure,
            )
        except Exception as e:
            await interaction.followup.send(f"❌ Upload fail: {e}", ephemeral=True)
            return
        up, sk, fail, total = result["uploaded"], result["skipped"], result["failed"], result["total"]
        lines = [
            f"✅ **{label}** complete!",
            f"➕ Added: **{len(up)}** • ⏭️ Skipped: **{len(sk)}** • ❌ Failed: **{len(fail)}**",
            f"📦 Server total: **{total}/50**",
        ]
        if up:
            sample = " ".join(f"`{n}`" for n in up[:15])
            lines.append(f"New: {sample}{' …' if len(up) > 15 else ''}")
        if fail:
            lines.append("Failed: " + ", ".join(f"`{n}`" for n in fail[:10]))
        if total >= 50 and sk:
            lines.append("ℹ️ 50 emoji limit full hai — pehle kuch emojis delete karo.")
        text = "\n".join(lines)
        try:
            await interaction.edit_original_response(content=text)
        except Exception:
            await interaction.followup.send(text, ephemeral=True)

    @app_commands.command(name="all", description="Saare emojis add karo (emojigg static + animated + Allure)")
    async def add_all(self, interaction: discord.Interaction):
        await self._run_add(interaction, ("animated", "static"), True, "Emoji pack (all)")

    @app_commands.command(name="static", description="Sirf emojigg static emojis add karo")
    async def add_static(self, interaction: discord.Interaction):
        await self._run_add(interaction, ("static",), False, "Static emojis")

    @app_commands.command(name="animated", description="Sirf emojigg animated emojis add karo")
    async def add_animated(self, interaction: discord.Interaction):
        await self._run_add(interaction, ("animated",), False, "Animated emojis")

    @app_commands.command(name="allure", description="Sirf Allure pixel emojis add karo")
    async def add_allure(self, interaction: discord.Interaction):
        await self._run_add(interaction, (), True, "Allure emojis")


class AutoModGroup(app_commands.Group):
    def __init__(self):
        super().__init__(
            name="automod",
            description="Abuse monitor on/off karo (default ON)",
            default_permissions=discord.Permissions(manage_guild=True),
        )

    @app_commands.command(name="on", description="AutoMod ON karo (abuse/spam pe auto mute)")
    async def automod_on(self, interaction: discord.Interaction):
        STATE["enabled"] = True
        save_state(STATE)
        embed = discord.Embed(
            title="🛡️ AutoMod — ON",
            description=(
                "Abuse/spam monitor active hai.\n\n"
                "**Escalation (daily reset at midnight IST):**\n"
                "• 1st violation → ⚠️ **Public warning** (message delete, no mute)\n"
                "• 2nd violation → 🔇 **5 minutes** mute\n"
                "• 3rd violation → 🔇 **10 minutes** mute\n"
                "• 4th violation → 🔇 **30 minutes** mute\n"
                "• 5th+ violation → 🔇 **1 day** mute (final)\n\n"
                "Abusive words, copy-paste spam aur flood sab detect honge."
            ),
            color=0x2ECC71,
        )
        if LIMITED:
            embed.add_field(
                name="⚠️ Limited Mode",
                value="Portal me Message Content + Server Members intent ON karke bot restart karo.",
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="off", description="AutoMod OFF karo")
    async def automod_off(self, interaction: discord.Interaction):
        STATE["enabled"] = False
        save_state(STATE)
        await interaction.response.send_message(
            "🛑 **AutoMod OFF** kar diya gaya. `/automod on` se wapas chalu karo.",
            ephemeral=True,
        )

    @app_commands.command(name="status", description="AutoMod status aur recent violations dekho")
    async def automod_status(self, interaction: discord.Interaction):
        enabled = STATE.get("enabled", True)
        viols = STATE.get("violations", {})
        now_ts = time.time()
        active = [
            (uid, rec) for uid, rec in viols.items()
            if int(rec.get("count", 0)) > 0
            and (not rec.get("last") or now_ts - float(rec.get("last") or 0) <= VIOLATION_RESET)
        ]
        embed = discord.Embed(
            title="🛡️ AutoMod Status",
            color=0x2ECC71 if enabled else 0x95A5A6,
        )
        embed.add_field(name="State", value="✅ ON" if enabled else "🛑 OFF", inline=True)
        embed.add_field(name="Active Strikes", value=str(len(active)), inline=True)
        embed.add_field(name="Flood Limit", value=f"{FLOOD_LIMIT} msgs / {int(FLOOD_WINDOW)}s", inline=True)
        embed.add_field(
            name="Escalation",
            value=("1st → Warning • 2nd → 5m • 3rd → 10m • 4th → 30m • 5th+ → 1 day\n"
                   "Severe abuse starts at 5m minimum. Strikes persist across timeouts and only reset after 24h clean."),
            inline=False,
        )
        if active:
            active.sort(key=lambda x: -x[1].get("count", 0))
            embed.add_field(
                name="Users with violations",
                value="\n".join(f"<@{uid}> — {rec['count']} violation(s)" for uid, rec in active[:8]),
                inline=False,
            )
        if LIMITED:
            embed.add_field(
                name="🔎 Monitoring (REST Polling Mode)",
                value=("✅ Abuse + spam + invisible-spam monitoring active (3s poll).\n"
                       "⚠️ On-join auto-role ke liye Developer Portal me **Server Members Intent** ON karke restart karo."),
                inline=False,
            )
        else:
            embed.add_field(name="Monitoring", value="✅ Message content + member events active", inline=False)
        embed.set_footer(text="MCXSUPERX AutoMod • Made by RockSky1")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="reset", description="Ek user ke violations reset karo")
    @app_commands.describe(user="Jis user ke violations reset karne hain")
    async def automod_reset(self, interaction: discord.Interaction, user: discord.User):
        STATE["violations"].pop(str(user.id), None)
        save_state(STATE)
        await interaction.response.send_message(
            f"✅ {user.mention} ke violations reset ho gaye.", ephemeral=True
        )


class RolesGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="roles", description="Role styling aur auto role sync")

    @app_commands.command(name="sync", description="Member role sabhi users ko do (missing members)")
    @app_commands.default_permissions(manage_roles=True)
    async def sync(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild.id != GUILD_ID:
            await interaction.followup.send("❌ Ye command sirf MCXSUPERX server me chalegi.", ephemeral=True)
            return
        if LIMITED:
            await interaction.followup.send(
                "⚠️ Server Members intent OFF hai isliye member list nahi mil rahi.\n"
                "Developer Portal me **Server Members Intent** ON karke bot restart karo, phir `/roles sync` chalao.",
                ephemeral=True,
            )
            return
        added = await sync_member_roles(guild)
        if added < 0:
            await interaction.followup.send("❌ Member role nahi mila (rename/delete ho gaya?).", ephemeral=True)
            return
        await interaction.followup.send(
            f"✅ Auto Role Sync complete — **{added}** members ko Member role diya.\n"
            "New joiners ko automatically Member role milega.",
            ephemeral=True,
        )

    @app_commands.command(name="info", description="Server roles ki styling dekho")
    async def info(self, interaction: discord.Interaction):
        roles = [r for r in interaction.guild.roles if r.name != "@everyone"]
        roles.sort(key=lambda r: r.position, reverse=True)
        lines = [f"✦ **{r.name}** — `{r.position}`" for r in roles[:20]]
        embed = discord.Embed(
            title="🎭 MCXSUPERX Roles",
            description="\n".join(lines) or "Koi role nahi",
            color=0x9B59B6,
        )
        embed.set_footer(text="Styled with small-caps + icons • Made by RockSky1")
        await interaction.response.send_message(embed=embed, ephemeral=True)


# ---------------------------------------------------------------------------
# Bot factory
# ---------------------------------------------------------------------------

INVISIBLE_CHARS = "\u3164\u2800\u200b\u200c\u200d\ufeff\u2060\u00a0 \n\t\r"


def _is_invisible_spam(content: str) -> bool:
    if not content:
        return False
    return content.strip(INVISIBLE_CHARS) == ""


def _rest_next_mute(count: int):
    return _next_mute(count)


def rest_apply_violation(api: DiscordAPI, guild_id: str, channel_id: str, message_id: str,
                         user_id: str, reason: str, content: str = "",
                         severity: str = "normal"):
    now = time.time()
    uid = str(user_id)
    rec = _violation_record(uid)
    rec["count"] = int(rec.get("count", 0)) + 1
    if severity == "high" and rec["count"] < 2:
        rec["count"] = 2
    rec["last"] = now
    rec["last_reason"] = reason
    rec["last_content"] = (content or "")[:500]
    rec["last_channel"] = str(channel_id)
    rec["last_message"] = str(message_id)
    rec["last_source"] = "AutoMod"
    rec["severity"] = severity
    rec.setdefault("history", []).append({
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "reason": reason,
        "content": (content or "")[:300],
        "severity": severity,
        "source": "AutoMod",
        "channel": str(channel_id),
        "message": str(message_id),
    })
    if len(rec["history"]) > 12:
        del rec["history"][:-12]
    STATE["violations"][uid] = rec
    save_state(STATE)
    seconds, label = _rest_next_mute(rec["count"])
    is_warning = seconds <= 0
    if not is_warning:
        until = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
        try:
            api.request("PATCH", f"/guilds/{guild_id}/members/{user_id}", {
                "communication_disabled_until": until.isoformat(),
            })
        except Exception as e:
            print(f"[!] REST timeout failed for {user_id}: {e}", flush=True)
    deleted = False
    try:
        api.request("DELETE", f"/channels/{channel_id}/messages/{message_id}")
        deleted = True
    except Exception:
        pass
    action_txt = (
        f"Warning (no mute) • Violation #{rec['count']}"
        if is_warning
        else f"Timeout {label} • Violation #{rec['count']}"
    )
    # post detailed mod-log embed (with offending content as proof)
    try:
        chans = api.request("GET", f"/guilds/{guild_id}/channels") or []
        modlog = None
        for c in chans:
            lname = c["name"].lower()
            if c.get("type") == 0 and ("ᴍᴏᴅ-ʟᴏɢꜱ" in lname or "mod-logs" in lname):
                modlog = c["id"]
                break
        if modlog:
            fields = [
                {"name": "User", "value": f"<@{user_id}> (`{user_id}`)", "inline": True},
                {"name": "Channel", "value": f"<#{channel_id}>", "inline": True},
                {"name": "Action", "value": action_txt, "inline": True},
                {"name": "Reason", "value": reason[:1000], "inline": False},
            ]
            if content:
                fields.append({
                    "name": "Proof",
                    "value": f"```{(content[:280]).replace('```', '` ` `')}```",
                    "inline": False,
                })
            api.request("POST", f"/channels/{modlog}/messages", {
                "embeds": [{
                    "title": f"AutoMod Warning ({severity.upper()})" if is_warning and severity == "high"
                             else ("AutoMod Warning" if is_warning else "AutoMod Action"),
                    "color": 0xF59E0B if is_warning else 0xE74C3C,
                    "fields": fields,
                    "footer": {"text": "McxBot AI • Powered By RockSky1"},
                }]
            })
    except Exception as e:
        print(f"[!] modlog post failed: {e}", flush=True)

    # public timeout/warning notice with clear reason (so players know why muted)
    notice_id = None
    try:
        if is_warning:
            title = "AutoMod • Warning"
            desc = (
                f"<@{user_id}> — **Warning issued**\n\n"
                f"**Reason:** {reason}\n**Strike:** #{rec['count']}\n"
                f"**Action:** Message deleted • Next violation will mute you."
            )
            color = 0xF59E0B
        else:
            title = "AutoMod • Timeout"
            desc = (
                f"<@{user_id}> has been **muted for {label}**.\n\n"
                f"**Reason:** {reason}\n**Strike:** #{rec['count']}\n"
                f"**Action:** {'Message deleted • ' if deleted else ''}Timeout applied"
            )
            color = 0xE74C3C
        resp = api.request("POST", f"/channels/{channel_id}/messages", {
            "embeds": [{
                "title": title,
                "description": desc,
                "color": color,
                "footer": {"text": "McxBot AI • Powered By RockSky1"},
            }],
            "allowed_mentions": {"parse": ["users"]},
        })
        if isinstance(resp, dict):
            notice_id = resp.get("id")
    except Exception as e:
        print(f"[!] public mod notice failed: {e}", flush=True)
    print(f"[mod] {user_id} {'warning' if is_warning else 'muted ' + label} ({reason}) viol#{rec['count']}", flush=True)
    return seconds, label, rec["count"], notice_id


class RestAutoModPoller:
    """Polls channel messages over REST, so AutoMod works even without privileged intents."""

    def __init__(self):
        self.last_ids: dict[str, str] = {}
        self.primed = False
        self.user_times: dict[str, deque] = defaultdict(deque)
        self.dup_times: dict[str, deque] = defaultdict(deque)
        self.pending_deletes = []
        self._guild_owner_id = None
        self._roles_at = 0.0
        self._role_perms: dict[str, int] = {}
        self._role_names: dict[str, str] = {}
        self._staff_cache: dict[str, tuple[float, bool]] = {}

    def _load_roles_sync(self, api: DiscordAPI, guild_id: str):
        if time.time() - self._roles_at < 300 and self._role_perms:
            return
        try:
            g = api.request("GET", f"/guilds/{guild_id}") or {}
            self._guild_owner_id = str(g.get("owner_id") or "")
        except Exception:
            pass
        try:
            roles = api.request("GET", f"/guilds/{guild_id}/roles") or []
            perms = {}
            names = {}
            for r in roles:
                rid = str(r.get("id"))
                try:
                    perms[rid] = int(r.get("permissions", 0))
                except Exception:
                    perms[rid] = 0
                names[rid] = str(r.get("name") or "")
            self._role_perms = perms
            self._role_names = names
        except Exception:
            pass
        self._roles_at = time.time()

    def _is_staff_rest_sync(self, api: DiscordAPI, guild_id: str, uid: str) -> bool:
        uid = str(uid)
        cached = self._staff_cache.get(uid)
        now = time.time()
        if cached and now - cached[0] < 60:
            return cached[1]
        self._load_roles_sync(api, guild_id)
        staff = uid in {str(self._guild_owner_id or ""), str(AI_OWNER_ID)}
        if not staff:
            try:
                member = api.request("GET", f"/guilds/{guild_id}/members/{uid}") or {}
                role_ids = member.get("roles") or []
                ADMIN = 1 << 3
                MANAGE_MESSAGES = 1 << 13
                for rid in role_ids:
                    rid = str(rid)
                    perm = self._role_perms.get(rid, 0)
                    if perm & (ADMIN | MANAGE_MESSAGES):
                        staff = True
                        break
                    rname = self._role_names.get(rid, "").lower()
                    if any(k in rname for k in ("owner", "admin", "moderator", "staff", "helper")):
                        staff = True
                        break
            except Exception:
                pass
        self._staff_cache[uid] = (now, staff)
        return staff

    async def init(self, api: DiscordAPI, guild_id: str):
        try:
            chans = await asyncio.to_thread(api.request, "GET", f"/guilds/{guild_id}/channels") or []
        except Exception as e:
            print(f"[!] poller init channels failed: {e}", flush=True)
            return
        for c in chans:
            if c.get("type") != 0:
                continue
            try:
                ms = await asyncio.to_thread(
                    api.request, "GET", f"/channels/{c['id']}/messages?limit=1"
                ) or []
                if ms:
                    self.last_ids[c["id"]] = ms[0]["id"]
                else:
                    self.last_ids[c["id"]] = "0"
            except Exception:
                pass
        self.primed = True
        print(f"[+] REST AutoMod poller ready on {len(self.last_ids)} text channels", flush=True)

    async def _cleanup_pending(self, api: DiscordAPI):
        now = time.time()
        keep = []
        for delete_at, cid, mid in self.pending_deletes:
            if now >= delete_at:
                try:
                    await asyncio.to_thread(
                        api.request, "DELETE", f"/channels/{cid}/messages/{mid}"
                    )
                except Exception:
                    pass
            else:
                keep.append((delete_at, cid, mid))
        self.pending_deletes = keep

    async def poll_once(self, api: DiscordAPI, guild_id: str):
        if not self.primed or not STATE.get("enabled", True):
            return
        for cid, last in list(self.last_ids.items()):
            try:
                ms = await asyncio.to_thread(
                    api.request, "GET", f"/channels/{cid}/messages?after={last}&limit=50"
                ) or []
            except Exception:
                continue
            if not ms:
                continue
            ms.sort(key=lambda m: int(m["id"]))
            self.last_ids[cid] = ms[-1]["id"]
            for m in ms:
                author = m.get("author") or {}
                if author.get("bot") or author.get("system"):
                    continue
                uid = author.get("id")
                content = m.get("content") or ""
                if m.get("webhook_id"):
                    continue
                # Staff/owners are exempt from AutoMod (checked before any strike/timeout logic).
                if await asyncio.to_thread(self._is_staff_rest_sync, api, guild_id, uid):
                    continue
                reason = None
                severity = "normal"
                if _is_invisible_spam(content):
                    reason = "Invisible / blank spam"
                else:
                    now = time.time()
                    dq = self.user_times[uid]
                    dq.append(now)
                    while dq and now - dq[0][0] > FLOOD_WINDOW:
                        dq.popleft()
                    dup = self.dup_times.setdefault(uid, deque())
                    dtext = re.sub(r"\s+", " ", content.strip().lower())
                    if len(dtext) >= 4:
                        dup.append((now, dtext))
                    while dup and now - dup[0][0] > DUP_WINDOW:
                        dup.popleft()
                    if len(dq) >= FLOOD_LIMIT:
                        dq.clear()
                        reason = "Spam / flood (बहुत जल्दी messages)"
                    elif len(dtext) >= 4 and sum(1 for _, t in dup if t == dtext) >= DUP_LIMIT:
                        dup.clear()
                        reason = "Copy-paste spam (same message repeated)"
                    else:
                        hit = _abuse_hit(content)
                        if hit:
                            word, severity = hit
                            reason = "Severe abusive language" if severity == "high" else "Abusive language"
                if reason:
                    res = await asyncio.to_thread(
                        rest_apply_violation, api, guild_id, cid, m["id"], uid,
                        reason, content, severity,
                    )
                    if isinstance(res, tuple) and len(res) >= 4 and res[3]:
                        self.pending_deletes.append((time.time() + 45, cid, res[3]))

    async def run(self, get_api, guild_id: str):
        while True:
            try:
                api = get_api()
                if not self.primed:
                    await self.init(api, guild_id)
                else:
                    await self.poll_once(api, guild_id)
                    await self._cleanup_pending(api)
            except Exception as e:
                print(f"[!] poller error: {e}", flush=True)
            await asyncio.sleep(3)


MEMBER_COUNT_HINTS = ["ᴍᴇᴍʙᴇʀꜱ:", "ᴍᴇᴍʙᴇʀꜱ", "member-count", "ᴍᴇᴍʙᴇʀ-ᴄᴏᴜɴᴛ"]


async def _update_member_count(get_api, guild_id: str):
    api = get_api()
    try:
        g = await asyncio.to_thread(api.request, "GET", f"/guilds/{guild_id}?with_counts=true")
        count = g.get("approximate_member_count") or 0
        chans = await asyncio.to_thread(api.request, "GET", f"/guilds/{guild_id}/channels") or []
        for c in chans:
            if c.get("type") == 2 and any(h in c["name"] for h in MEMBER_COUNT_HINTS):
                new_name = f"📊・ᴍᴇᴍʙᴇʀꜱ: {count}"
                if c["name"] != new_name:
                    await asyncio.to_thread(api.request, "PATCH", f"/channels/{c['id']}", {"name": new_name})
                break
    except Exception as e:
        print(f"[!] member count update failed: {e}", flush=True)


async def _member_count_loop(get_api, guild_id: str):
    while True:
        await _update_member_count(get_api, guild_id)
        await asyncio.sleep(45)


def _welcome_payload(guild, member):
    """Clean MineBots-style welcome message + dynamic animated card."""
    import io
    emojis = {e.name: f"<{'a' if e.animated else ''}:{e.name}:{e.id}>" for e in (guild.emojis if guild else [])}
    E = lambda n, d: emojis.get(n, d)
    arrived = E("a_arrived", "✨")
    verified = E("a_verified", "✅")
    link_ic = E("a_link", "🔗")

    rules_ch = discord.utils.get(guild.channels, name=lambda n: n and "ʀᴜʟᴇꜱ" in n)
    gen_ch = discord.utils.get(guild.channels, name=lambda n: n and "ɢᴇɴᴇʀᴀʟ" in n)
    vids_ch = discord.utils.get(guild.channels, name=lambda n: n and "ɴᴇᴡ-ᴠɪᴅᴇᴏꜱ" in n)
    count = guild.member_count or 0
    m = lambda c: c.mention if c else "—"

    description = (
        f"Hey {member.mention}, welcome to **MCXSUPERX**! 🎉\n\n"
        f"👤 Member: `{member.name}`\n"
        f"💎 Member #: `#{count}`\n"
        f"{verified} Auto-Role: `⛏️ Member`\n\n"
        f"📜 {m(rules_ch)}  •  💬 {m(gen_ch)}  •  🎬 {m(vids_ch)}\n"
        f"{link_ic} https://www.youtube.com/@MCxSUPERx-1M"
    )
    embed = discord.Embed(
        title=f"🔥 NEW MEMBER ARRIVED {arrived}",
        description=description,
        color=0x2F7CF6,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"MCXSUPERX • Member #{count}")
    file = None
    try:
        from welcome_assets import make_welcome_card
        card = make_welcome_card(member.name, count)
        file = discord.File(io.BytesIO(card.getvalue()), filename="welcome.gif")
        embed.set_image(url="attachment://welcome.gif")
    except Exception as e:
        print(f"[!] welcome card generation failed: {e}", flush=True)
    return embed, file


_AI_MEMORY = defaultdict(lambda: deque(maxlen=8))
_AI_COOLDOWN: dict[int, float] = {}
_AI_STAFF_HINTS = ("owner", "admin", "moderator", "helper", "content", "media", "bestie")
_AI_STARTED_AT = time.time()


def _actor_handle_keys(actor) -> set[str]:
    names = {
        getattr(actor, "name", "") or "",
        getattr(actor, "display_name", "") or "",
        getattr(actor, "global_name", "") or "",
    }
    return {ai_compact(n) for n in names if str(n).strip()}


def _is_top_owner_actor(actor, guild=None) -> bool:
    if actor is None:
        return False
    if getattr(actor, "id", None) == AI_OWNER_ID:
        return True
    if guild is not None and getattr(actor, "id", None) == getattr(guild, "owner_id", None):
        return True
    return bool(_actor_handle_keys(actor) & {"mcxsuperx90059", "mcxsuperx", "rocksky1"})


def _is_ai_staff(member) -> bool:
    """MCXSUPERX + RockSky1 (owners) and staff can use agentic AI actions."""
    if member is None:
        return False
    if getattr(member, "id", None) == AI_OWNER_ID:
        return True
    if _actor_handle_keys(member) & {"mcxsuperx90059", "mcxsuperx", "rocksky1"}:
        return True
    guild = getattr(member, "guild", None)
    if guild and member.id == guild.owner_id:
        return True
    perms = getattr(member, "guild_permissions", None)
    if perms and (
        perms.administrator or perms.manage_guild or perms.manage_roles
        or perms.manage_messages or perms.moderate_members or perms.kick_members or perms.ban_members
    ):
        return True
    try:
        return any(
            any(h in ai_compact(r.name) for h in _AI_STAFF_HINTS)
            for r in member.roles if not r.is_default()
        )
    except Exception:
        return False


def _ai_actions_lines(actions):
    return "\n".join(
        f"{'✅' if a.get('ok') else '⚠️'} `{a.get('name')}`"
        + (f" — {a.get('summary')}" if a.get("summary") else "")
        for a in (actions or [])[:15]
    )[:1024]


_BOT_AVATAR_URL: str = ""


def _ai_brand_icon() -> str | None:
    return _BOT_AVATAR_URL or None


def _ai_result_embed(reply: str, actions: list, agent_mode: bool) -> discord.Embed:
    embed = discord.Embed(
        description=(reply or "Done.")[:4000],
        color=0x2F7CF6,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_author(
        name="McxBot AI Agent" if agent_mode else "McxBot AI",
        icon_url=_ai_brand_icon(),
    )
    if actions:
        embed.add_field(name="🛠 Tools Executed", value=_ai_actions_lines(actions) or "—", inline=False)
    actions_count = len(actions or [])
    embed.set_footer(
        text=f"McxBot AI • Powered By RockSky1" + (f" • {actions_count} action(s)" if actions_count else "")
    )
    return embed


def _ai_error_embed(error: str) -> discord.Embed:
    msg = str(error or "Unknown error")
    low = msg.lower()
    if "NVIDIA_API_KEY" in msg or "not configured" in msg:
        msg = "AI abhi configure nahi hai. Render environment me `NVIDIA_API_KEY` add karo, phir bot restart karo."
    elif "content safety screening" in low or "safety" in low and "unavailable" in low:
        msg = "AI ka media safety check abhi temporarily down hai. Thodi der baad try karo, ya bina image ke pucho."
    elif "(503)" in low or "(502)" in low or "(429)" in low or "temporarily unavailable" in low:
        msg = "AI service abhi thoda busy hai. Thodi der baad try karo."
    elif "(401)" in low or "(403)" in low:
        msg = "AI key invalid lag rahi hai. Render me `NVIDIA_API_KEY` check karo."
    emb = discord.Embed(
        description=msg[:1000],
        color=0xEF4444,
    )
    emb.set_author(name="McxBot AI", icon_url=_ai_brand_icon())
    emb.set_footer(text="McxBot AI • Powered By RockSky1")
    return emb


async def _run_ai_for(client, guild, channel, actor, prompt: str, *, history_key=None, attachments=None):
    if not ai_configured():
        raise AIError("NVIDIA_API_KEY is not configured")
    agent_mode = _is_ai_staff(actor)
    hist = _AI_MEMORY[history_key] if history_key else deque(maxlen=8)
    result = await run_agent(
        guild, channel, actor, prompt,
        client=client, state=STATE, save_state=lambda: save_state(STATE),
        history=list(hist),
        attachments=attachments,
        allowed_tools=None if agent_mode else PUBLIC_TOOL_NAMES,
    )
    reply = result.get("reply") or "Done."
    actions = result.get("actions") or []
    hist.append({"role": "user", "content": prompt[:1500]})
    hist.append({"role": "assistant", "content": reply[:1500]})
    return reply, actions, agent_mode


def _is_reply_to_bot(message: discord.Message, client) -> bool:
    ref = getattr(message, "reference", None)
    if not ref:
        return False
    resolved = getattr(ref, "resolved", None)
    try:
        return isinstance(resolved, discord.Message) and resolved.author.id == client.user.id
    except Exception:
        return False


_AI_MENTION_TIMES: dict[int, deque] = defaultdict(deque)


def _ai_mention_spam(message: discord.Message) -> bool:
    """True if a normal member is spamming AI mentions/replies (nuisance behaviour)."""
    guild = message.guild
    member = message.author if isinstance(message.author, discord.Member) else (guild.get_member(message.author.id) if guild else None)
    if member is None or _is_staff(member) or _is_ai_staff(member):
        return False
    now = time.time()
    dq = _AI_MENTION_TIMES[message.author.id]
    dq.append(now)
    while dq and now - dq[0] > 60.0:
        dq.popleft()
    return len(dq) >= 5


async def _handle_ai_mention(message: discord.Message, client):
    if not ai_configured():
        return
    if _ai_mention_spam(message):
        _AI_MENTION_TIMES[message.author.id].clear()
        await _apply_violation(message, "AI spam / excessive mentions")
        return
    now = time.time()
    if now - _AI_COOLDOWN.get(message.author.id, 0) < 3.0:
        return
    _AI_COOLDOWN[message.author.id] = now
    prompt = (message.content or "")
    if client.user:
        prompt = prompt.replace(f"<@{client.user.id}>", "").replace(f"<@!{client.user.id}>", "")
    prompt = prompt.strip()
    atts = list(message.attachments) if message.attachments else []
    # Also pull attachments from the message being replied to (e.g. reply to an image with "@bot see this")
    try:
        ref = message.reference.resolved if message.reference else None
        if ref is None and message.reference and getattr(message.reference, "message_id", None):
            ref = await message.channel.fetch_message(message.reference.message_id)
        if ref is not None and getattr(ref, "attachments", None):
            atts += list(ref.attachments)
            if not prompt:
                ref_text = (getattr(ref, "content", "") or "").strip()
                if ref_text:
                    prompt = f"Analyze the attached media (replied message text: {ref_text[:500]})"
    except Exception:
        pass
    # de-duplicate by url
    seen_urls = set()
    uniq_atts = []
    for a in atts:
        u = getattr(a, "url", None) or (a.get("url") if isinstance(a, dict) else None)
        if u and u not in seen_urls:
            seen_urls.add(u)
            uniq_atts.append(a)
    if not prompt:
        prompt = "Analyze the attached image/GIF/file and describe what is in it." if uniq_atts else "Hello! Briefly introduce yourself and what you can do here."
    key = (message.channel.id, message.author.id)
    try:
        async with message.channel.typing():
            reply, actions, agent_mode = await _run_ai_for(
                client, message.guild, message.channel, message.author, prompt,
                history_key=key, attachments=uniq_atts if uniq_atts else None,
            )
        await message.reply(embed=_ai_result_embed(reply, actions, agent_mode), mention_author=False)
    except Exception as e:
        print(f"[!] AI mention reply failed: {e}", flush=True)
        try:
            await message.reply(embed=_ai_error_embed(str(e)), mention_author=False)
        except Exception:
            pass


_MCX_ID_COOLDOWN: dict[int, float] = {}


def _is_mcx_handle_actor(actor) -> bool:
    return bool(_actor_handle_keys(actor) & {"mcxsuperx90059", "mcxsuperx"})


def _owner_members(guild):
    """Return unique owner Member objects: MCXSUPERX, RockSky1, server owner."""
    found = {}
    if guild is None:
        return []
    for m in guild.members:
        if _is_top_owner_actor(m, guild):
            found[m.id] = m
    for mid in (AI_OWNER_ID, getattr(guild, "owner_id", None)):
        if mid and mid not in found:
            m = guild.get_member(mid)
            if m:
                found[m.id] = m
    if guild.owner and guild.owner.id not in found:
        found[guild.owner.id] = guild.owner
    # MCXSUPERX first, RockSky1 second
    def rank(m):
        keys = _actor_handle_keys(m)
        if keys & {"mcxsuperx90059", "mcxsuperx"}:
            return 0
        if keys & {"rocksky1"} or m.id == AI_OWNER_ID:
            return 1
        return 2
    return sorted(found.values(), key=rank)


def _mcx_identity_embed(guild) -> discord.Embed:
    emojis = {e.name: f"<{'a' if e.animated else ''}:{e.name}:{e.id}>" for e in (guild.emojis if guild else [])}
    E = lambda n, d: emojis.get(n, d)
    embed = discord.Embed(
        title=f"🎬 MCXSUPERX — WHO IS MCX? {E('a_arrived', '✨')}",
        description=(
            f"**MCXSUPERX** is the YouTuber and owner of this server {E('al_party', '🎉')}\n\n"
            f"⛏️ **Content:** Minecraft videos, shorts, streams, builds, seeds & memes\n"
            f"🖥️ **Discord:** `{MCX_HANDLE}` (server owner / top priority)\n"
            f"🤖 **Bot:** McxBot — made by **RockSky1** (`{ROCK_HANDLE}`)\n\n"
            f"▶️ **YouTube Channel:** {YOUTUBE_URL}\n"
            f"🎬 **Videos:** {YOUTUBE_VIDEOS}\n"
            f"🔴 **Streams:** {YOUTUBE_STREAMS}\n"
            f"🔔 **Subscribe:** {YOUTUBE_URL}?sub_confirmation=1"
        ),
        color=0xE74C3C,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    if guild and guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    embed.set_footer(text="McxBot AI • Powered By RockSky1")
    return embed


def _asks_about_mcx(message: discord.Message, guild) -> bool:
    content = (message.content or "").lower()
    if not content:
        return False
    compact_c = ai_compact(content)
    explicit_keys = (
        "mcxkon", "mcxkaun", "mcxkya", "whoismcx", "mcxkaunhai", "mcxkonhai",
        "mcxsuperxkon", "mcxsuperxkaun", "mcxsuperxkya", "mcxsuperxwho",
        "whoismcxsuperx", "mcxabout", "mcxintro", "mcxsuperxabout", "mcxsuperxintro",
    )
    if any(k in compact_c for k in explicit_keys):
        return True
    if re.search(r"mcx(superx)?\s*(kon|kaun|who)\s*(hai|h|is)?", content):
        return True
    return False


async def _handle_mcx_identity_question(message: discord.Message):
    now = time.time()
    if now - _MCX_ID_COOLDOWN.get(message.channel.id, 0) < 8.0:
        return
    _MCX_ID_COOLDOWN[message.channel.id] = now
    try:
        await message.reply(embed=_mcx_identity_embed(message.guild), mention_author=True)
    except Exception as e:
        print(f"[!] MCX identity reply failed: {e}", flush=True)


async def _handle_ai_dm(message: discord.Message, client):
    if not ai_configured():
        return
    now = time.time()
    if now - _AI_COOLDOWN.get(message.author.id, 0) < 3.0:
        return
    _AI_COOLDOWN[message.author.id] = now
    guild = client.get_guild(GUILD_ID)
    actor = None
    if guild:
        actor = guild.get_member(message.author.id)
    actor_obj = actor or message.author
    prompt = (message.content or "").strip()
    if not prompt and message.attachments:
        prompt = "Analyze the attached file/image/GIF and explain what it is."
    if not prompt:
        prompt = "Hello! Briefly introduce yourself."
    key = ("dm", message.author.id)
    try:
        async with message.channel.typing():
            reply, actions, agent_mode = await _run_ai_for(
                client, guild, None, actor_obj, prompt, history_key=key,
                attachments=list(message.attachments) if message.attachments else None,
            )
        await message.reply(embed=_ai_result_embed(reply, actions, agent_mode))
    except Exception as e:
        print(f"[!] AI DM reply failed for {message.author}: {e}", flush=True)
        try:
            await message.reply(embed=_ai_error_embed(str(e)))
        except Exception:
            pass


BOOSTER_ROLE_HINTS = ["ʙᴏᴏꜱᴛᴇʀ", "booster"]


def _booster_role(guild):
    for r in guild.roles:
        if any(h in r.name.lower() for h in BOOSTER_ROLE_HINTS):
            return r
    return None


def _boost_payload(guild, member):
    try:
        count = guild.premium_subscription_count or 0
        tier = guild.premium_tier or 0
    except Exception:
        count, tier = 0, 0
    if count < 2:
        target, next_level = 2, 1
    elif count < 7:
        target, next_level = 7, 2
    elif count < 14:
        target, next_level = 14, 3
    else:
        target, next_level = 14, 3
    level_up = count in (2, 7, 14)

    lines = [
        f"Thank you {member.mention} for boosting **MCXSUPERX**! 🎉",
        "",
        f"🚀 Boost Streak: `#{count}`",
        f"💎 Booster role: `🚀 ┃ ʙᴏᴏꜱᴛᴇʀ`",
        f"📈 Server Level: `Level {tier}`",
    ]
    if count >= 14:
        lines.append("🏆 Max level reached!")
    else:
        lines.append(f"🎯 `{target - count}` more boost(s) → Level {next_level} ({count}/{target})")
    if level_up:
        lines.insert(1, f"🎊 **Server Level Up!** Now **Level {tier}**")

    embed = discord.Embed(
        title="🚀 SERVER BOOSTED!",
        description="\n".join(lines),
        color=0xFF73FA,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.set_footer(text=f"MCXSUPERX • Boost #{count}")
    return embed


async def _handle_boost(guild, member):
    role = _booster_role(guild)
    if role and role not in member.roles:
        try:
            await member.add_roles(role, reason="Server Boost reward")
        except Exception as e:
            print(f"[!] booster role assign failed: {e}", flush=True)
    ch = _find_channel(guild, ["ʙᴏᴏꜱᴛ", "boost"]) or _find_channel(guild, ["ᴡᴇʟᴄᴏᴍᴇ", "welcome"])
    if ch:
        try:
            await ch.send(content=f"🚀 {member.mention} ne server boost kiya! 🎉", embed=_boost_payload(guild, member))
        except Exception as e:
            print(f"[!] boost message failed: {e}", flush=True)
    # DM the booster too
    try:
        await member.send(
            content="🚀 **Thank you for boosting MCXSUPERX!** 🎉",
            embed=_boost_payload(guild, member),
        )
        print(f"[+] Boost DM sent to {member}", flush=True)
    except Exception as e:
        print(f"[!] boost DM skipped for {member}: {e}", flush=True)


_YT_ID_CACHE: dict[str, str] = {}
# Hardcoded MCXSUPERX channels (no env needed):
# @MCxSUPERx-1M -> UCRGEU7QON08XlXBQUk8d8Jw | @mcxsuperx -> UCBb-f13stcjvYGyTLEJASyw
_YT_HARDCODED_CHANNELS = (
    "UCRGEU7QON08XlXBQUk8d8Jw",
    "UCBb-f13stcjvYGyTLEJASyw",
)
_YT_WATCHED_CHANNELS: set[str] = set()
_YT_PRIMARY_CHANNEL: str = ""
_YT_PROCESS_LOCK: Optional[asyncio.Lock] = None
_YT_WEBSUB_LAST: float = 0.0
_BOT_CLIENT = None


def _yt_lock() -> asyncio.Lock:
    global _YT_PROCESS_LOCK
    if _YT_PROCESS_LOCK is None:
        _YT_PROCESS_LOCK = asyncio.Lock()
    return _YT_PROCESS_LOCK
_YT_YTDLP_HANDLES = (
    "https://www.youtube.com/@MCxSUPERx-1M",
    "https://www.youtube.com/@mcxsuperx",
)
_YT_NORMAL_LINES = (
    "🎬 @everyone **New Video Uploaded!** 🔥",
    "▶️ @everyone **New Video Out Now!** 🎬",
    "🚀 @everyone **Fresh Video Dropped!** 🔥",
    "🎥 @everyone **Naya Video Uploaded!** ⚡",
)
_YT_HYPE_LINES = (
    "😱 @everyone **THIS IS CRAZYYYY!** 🤯🔥 Naya video aa gaya!",
    "🤯 @everyone **THIS IS INSANE!** 🔥 Dekho naya video!",
    "🔔 @everyone **THIS IS CRAZYYYY!** 🎬 Full video out now!",
    "💥 @everyone **THIS IS WILD!** 😱 Naya video uploaded!",
    "🤩 @everyone **THIS IS SO GOOD!** 🚀 Naya video aa gaya!",
)


def _yt_sources() -> list[str]:
    # Both channels are ALWAYS watched (hardcoded). Extra channels can still be added via env.
    items = list(_YT_HARDCODED_CHANNELS)
    raw = (os.environ.get("YOUTUBE_CHANNELS") or "").strip()
    if raw:
        for x in raw.split(","):
            x = x.strip()
            if x and x not in items:
                items.append(x)
    env_id = (os.environ.get("YOUTUBE_CHANNEL_ID") or "").strip()
    if env_id and env_id not in items:
        items.append(env_id)
    return items


async def _resolve_yt_source(source: str) -> str:
    """Resolve a channel ID / @handle / channel URL to a UC... channel ID."""
    source = str(source or "").strip()
    if not source:
        return ""
    if re.fullmatch(r"UC[a-zA-Z0-9_-]{20,}", source):
        return source
    if source in _YT_ID_CACHE:
        return _YT_ID_CACHE[source]
    url = source
    if not url.startswith("http"):
        handle = source if source.startswith("@") else "@" + source
        url = f"https://www.youtube.com/{handle}"
    url = url.split("?")[0].rstrip("/")
    try:
        import aiohttp
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        }
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as sess:
            for candidate in (url, url + "/videos"):
                try:
                    async with sess.get(candidate) as resp:
                        html = await resp.text()
                    m = re.search(r'"channelId"\s*:\s*"(UC[a-zA-Z0-9_-]{20,})"', html)
                    if not m:
                        m = re.search(r'channel/(UC[a-zA-Z0-9_-]{20,})', html)
                    if m:
                        cid = m.group(1)
                        _YT_ID_CACHE[source] = cid
                        print(f"[+] YouTube channel resolved: {source} -> {cid}", flush=True)
                        return cid
                except Exception:
                    continue
    except Exception as e:
        print(f"[!] YouTube resolve failed for {source}: {e}", flush=True)
    return ""


def _parse_yt_feed(text: str) -> list[dict]:
    import xml.etree.ElementTree as ET
    root = ET.fromstring(text)
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    out = []
    for entry in root.findall("atom:entry", ns):
        vid_el = entry.find("yt:videoId", ns)
        title_el = entry.find("atom:title", ns)
        pub_el = entry.find("atom:published", ns)
        link_el = entry.find("atom:link", ns)
        author_el = entry.find("atom:author/atom:name", ns)
        thumb_el = entry.find("media:group/media:thumbnail", ns)
        desc_el = entry.find("media:group/media:description", ns)
        chan_el = entry.find("yt:channelId", ns)
        vid = (vid_el.text if vid_el is not None else "") or ""
        if not vid:
            continue
        out.append({
            "id": vid.strip(),
            "title": (title_el.text if title_el is not None else "New video") or "New video",
            "published": (pub_el.text if pub_el is not None else "") or "",
            "url": (link_el.get("href") if link_el is not None else f"https://www.youtube.com/watch?v={vid}"),
            "author": (author_el.text if author_el is not None else "MCXSUPERX") or "MCXSUPERX",
            "thumbnail": (thumb_el.get("url") if thumb_el is not None else f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg"),
            "description": (desc_el.text if desc_el is not None else "") or "",
            "channel_id": ((chan_el.text if chan_el is not None else "") or "").strip(),
        })
    return out


async def _fetch_yt_feed(channel_id: str) -> list[dict]:
    import aiohttp
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
        "Accept": "application/atom+xml, application/xml, text/xml",
        "Cache-Control": "no-cache, no-store, max-age=0",
        "Pragma": "no-cache",
    }
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as sess:
        async with sess.get(url, params={"_": str(int(time.time()))}) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"YouTube feed HTTP {resp.status}")
            text = await resp.text()
    return _parse_yt_feed(text)


def _yt_published_dt(video: dict):
    raw = str(video.get("published") or "").strip()
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return None


def _yt_is_fresh(video: dict, max_age_hours: float = 24.0) -> bool:
    dt = _yt_published_dt(video)
    if dt is None:
        return True
    try:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        age = (datetime.datetime.now(datetime.timezone.utc) - dt).total_seconds()
        return -300 <= age <= max_age_hours * 3600
    except Exception:
        return True


async def _yt_process_channel_videos(client, cid: str, videos: list[dict]) -> None:
    """Post only the newest genuinely-new video for a watched channel. Never dump old backlog."""
    if not videos:
        return
    async with _yt_lock():
        guild = client.get_guild(GUILD_ID) if client is not None else None
        if guild is None:
            return
        state = STATE
        store = state.setdefault("yt_last_video_ids", {})
        posted_store = state.setdefault("yt_posted_video_ids", {})
        posted = posted_store.setdefault(cid, [])
        last_id = str(store.get(cid) or "")
        if not last_id and _YT_PRIMARY_CHANNEL and cid == _YT_PRIMARY_CHANNEL:
            last_id = str(state.get("yt_last_video_id") or "")
        if not last_id:
            store[cid] = videos[0]["id"]
            if not _YT_PRIMARY_CHANNEL or cid == _YT_PRIMARY_CHANNEL:
                state["yt_last_video_id"] = videos[0]["id"]
            latest_id = str(videos[0].get("id"))
            if latest_id not in posted:
                posted.append(latest_id)
                del posted[:-50]
            save_state(state)
            print(f"[YT] Baseline set for {cid}: {videos[0]['id']}", flush=True)
            return
        new_videos = []
        for v in videos:
            if str(v.get("id")) == last_id:
                break
            if v.get("channel_id") and v.get("channel_id") != cid:
                continue
            new_videos.append(v)
        if not new_videos:
            return
        video = new_videos[0]  # ONLY the newest upload — prevents random/old backlog spam
        vid_id = str(video.get("id"))
        if vid_id in posted:
            store[cid] = videos[0]["id"]
            save_state(state)
            print(f"[YT] Duplicate skipped for {cid}: {vid_id}", flush=True)
            return
        if not _yt_is_fresh(video, 24.0):
            store[cid] = videos[0]["id"]
            if vid_id not in posted:
                posted.append(vid_id)
                del posted[:-50]
            save_state(state)
            print(f"[YT] Skipped old backlog video for {cid}: {vid_id} ({video.get('published')})", flush=True)
            return
        channel = _find_new_videos_channel(guild)
        if channel is None:
            print("[!] YouTube notifier: New Videos channel not found", flush=True)
            return
        try:
            await _send_yt_notification(guild, channel, video)
        except Exception as e:
            print(f"[!] YT notify send failed: {e}", flush=True)
            return
        store[cid] = videos[0]["id"]
        if not _YT_PRIMARY_CHANNEL or cid == _YT_PRIMARY_CHANNEL:
            state["yt_last_video_id"] = videos[0]["id"]
        if vid_id not in posted:
            posted.append(vid_id)
            del posted[:-50]
        save_state(state)


def _yt_websub_callback_url() -> str:
    base = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if not base:
        return ""
    return base + "/youtube/callback"


async def _yt_ensure_websub(channel_ids: list[str], force: bool = False) -> None:
    global _YT_WEBSUB_LAST
    cb = _yt_websub_callback_url()
    if not cb:
        return
    now = time.time()
    if not force and now - _YT_WEBSUB_LAST < 43200:
        return
    _YT_WEBSUB_LAST = now
    try:
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            for cid in channel_ids:
                data = {
                    "hub.callback": cb,
                    "hub.topic": f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}",
                    "hub.mode": "subscribe",
                    "hub.verify": "async",
                    "hub.lease_seconds": "432000",
                }
                try:
                    async with sess.post("https://pubsubhubbub.appspot.com/subscribe", data=data) as resp:
                        print(f"[YT] WebSub subscribe {cid}: HTTP {resp.status}", flush=True)
                except Exception as e:
                    print(f"[!] WebSub subscribe failed for {cid}: {e}", flush=True)
    except Exception as e:
        print(f"[!] WebSub error: {e}", flush=True)


async def _yt_handle_push(xml_text: str) -> None:
    """Handle instant YouTube PubSubHubbub push notification."""
    try:
        videos = _parse_yt_feed(xml_text)
    except Exception as e:
        print(f"[!] YouTube push parse failed: {e}", flush=True)
        return
    if not videos:
        return
    client = _BOT_CLIENT
    if client is None or not _YT_WATCHED_CHANNELS:
        return
    grouped: dict[str, list[dict]] = {}
    for v in videos:
        cid = str(v.get("channel_id") or "").strip()
        if not cid or cid not in _YT_WATCHED_CHANNELS:
            continue
        grouped.setdefault(cid, []).append(v)
    for cid, vids in grouped.items():
        try:
            await _yt_process_channel_videos(client, cid, vids)
        except Exception as e:
            print(f"[!] YouTube push process error: {e}", flush=True)


def _find_new_videos_channel(guild):
    env_id = extract_id(os.environ.get("NEW_VIDEO_CHANNEL_ID") or "")
    if env_id:
        ch = guild.get_channel(env_id)
        if ch is not None:
            return ch
    for ch in guild.text_channels:
        c = ai_compact(ch.name)
        if "newvideo" in c or ("new" in c and "video" in c):
            return ch
    for ch in guild.text_channels:
        c = ai_compact(ch.name)
        if "youtube" in c or "ytnotif" in c or "video" in c:
            return ch
    return None


def _yt_emoji(guild, preferred=("a_arrived", "heart_rainbow", "al_party", "al_sparkles"), fallback="✨"):
    if guild is None:
        return fallback
    emojis = {e.name: e for e in getattr(guild, "emojis", [])}
    for name in preferred:
        e = emojis.get(name)
        if e:
            return f"<{'a' if e.animated else ''}:{e.name}:{e.id}>"
    return fallback


def _yt_partial_emoji(guild, preferred=("a_link", "a_verified")):
    if guild is None:
        return None
    emojis = {e.name: e for e in getattr(guild, "emojis", [])}
    for name in preferred:
        e = emojis.get(name)
        if e:
            try:
                return discord.PartialEmoji(name=e.name, id=e.id, animated=e.animated)
            except Exception:
                return None
    return None


def _yt_notify_embed(video: dict, hype: bool = False, guild=None) -> discord.Embed:
    title = (video.get("title") or "New video").strip()
    vid = video.get("id")
    url = video.get("url") or f"https://www.youtube.com/watch?v={vid}"
    thumb = video.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/maxresdefault.jpg"
    arrived = _yt_emoji(guild, ("a_arrived", "al_sparkles"), "✨")
    heart = _yt_emoji(guild, ("heart_rainbow", "al_heart"), "❤️")
    party = _yt_emoji(guild, ("al_party", "steve_cake"), "🎉")
    link_ic = _yt_emoji(guild, ("a_link", "al_sparkles"), "🔗")
    verified = _yt_emoji(guild, ("a_verified",), "✅")
    if hype:
        desc = (
            f"{heart} **THIS IS CRAZYYYY!** {party}\n\n"
            f"{arrived} **Full video abhi dekho — link neeche hai!**\n"
            f"{link_ic} [Watch on YouTube]({url}) {verified}"
        )
    else:
        desc = (
            f"{arrived} **Naya video upload ho gaya hai!** {party}\n\n"
            f"{heart} **Full video dekho aur channel subscribe karo:**\n"
            f"{link_ic} [Watch on YouTube]({url}) {verified}"
        )
    embed = discord.Embed(
        title=title[:256],
        url=url,
        description=desc[:4000],
        color=0xED1C24,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_author(name=f"{video.get('author') or 'MCXSUPERX'} • YouTube", url=YOUTUBE_URL)
    if thumb:
        embed.set_image(url=thumb)
    embed.set_footer(text="McxBot AI • Powered By RockSky1")
    return embed


class _YTWatchView(discord.ui.View):
    def __init__(self, url: str, emoji=None):
        super().__init__(timeout=None)
        btn = discord.ui.Button(
            label="Watch on YouTube",
            style=discord.ButtonStyle.link,
            url=url,
        )
        if emoji is not None:
            try:
                btn.emoji = emoji
            except Exception:
                pass
        else:
            btn.emoji = "▶️"
        self.add_item(btn)


async def _send_yt_notification(guild, channel, video):
    hype = random.random() < 0.3
    arrived = _yt_emoji(guild, ("a_arrived", "al_sparkles"), "✨")
    star = _yt_emoji(guild, ("heart_rainbow", "al_heart"), "❤️")
    dance = _yt_emoji(guild, ("steve_dance", "parrot_vibe", "al_party"), "🎉")
    link_ic = _yt_emoji(guild, ("a_link", "a_verified"), "🔗")
    if hype:
        content = f"{star} @everyone **THIS IS CRAZYYYY!** {dance} **Naya video aa gaya!** {arrived}"
    else:
        content = f"{arrived} @everyone **New Video Uploaded!** {dance} {link_ic}"
    embed = _yt_notify_embed(video, hype=hype, guild=guild)
    url = video.get("url") or f"https://www.youtube.com/watch?v={video.get('id')}"
    me = guild.me
    can_everyone = bool(me and channel.permissions_for(me).mention_everyone)
    if not can_everyone:
        content = content.replace("@everyone ", "").replace("@everyone", "")
    btn_emoji = _yt_partial_emoji(guild, ("a_link", "a_verified"))
    msg = await channel.send(
        content=content,
        embed=embed,
        view=_YTWatchView(url, emoji=btn_emoji),
        allowed_mentions=discord.AllowedMentions(everyone=can_everyone, roles=False, users=False),
    )
    print(f"[YT] Notified new video: {video.get('title')} ({video.get('id')})", flush=True)


async def _yt_video_notifier(client):
    """Instant YouTube notifier: WebSub push + fast RSS fallback poll."""
    global _YT_PRIMARY_CHANNEL
    interval = max(30, int(os.environ.get("YOUTUBE_POLL_SECONDS", "30")))
    await client.wait_until_ready()
    await asyncio.sleep(1)
    channels_to_watch: list[str] = []
    for src in _yt_sources():
        cid = await _resolve_yt_source(src)
        if cid and cid not in channels_to_watch:
            channels_to_watch.append(cid)
    if not channels_to_watch:
        print("[!] YouTube notifier OFF: could not resolve any channel ID (set YOUTUBE_CHANNELS in env)", flush=True)
        return
    _YT_WATCHED_CHANNELS.clear()
    _YT_WATCHED_CHANNELS.update(channels_to_watch)
    _YT_PRIMARY_CHANNEL = channels_to_watch[0]
    print(f"[+] YouTube video notifier: ON (WebSub push + RSS every {interval}s, channels: {', '.join(channels_to_watch)})", flush=True)
    await _yt_ensure_websub(channels_to_watch, force=True)
    while not client.is_closed():
        try:
            guild = client.get_guild(GUILD_ID)
            if guild is not None:
                for cid in list(channels_to_watch):
                    try:
                        videos = await _fetch_yt_feed(cid)
                    except Exception as e:
                        print(f"[!] YT feed error for {cid}: {e}", flush=True)
                        continue
                    if not videos:
                        continue
                    try:
                        await _yt_process_channel_videos(client, cid, videos)
                    except Exception as e:
                        print(f"[!] YT process error for {cid}: {e}", flush=True)
            await _yt_ensure_websub(channels_to_watch)
        except Exception as e:
            print(f"[!] YouTube notifier error: {e}", flush=True)
        await asyncio.sleep(interval)


_AI_SCAN_LAST: dict[int, int] = {}
_AI_SCAN_HANDLED: set[str] = set()
_AI_SCAN_EXCLUDE_HINTS = (
    "modlog", "botcommand", "rules", "announcement", "social", "boost", "welcome",
    "ticket", "owner", "admin", "staff", "log", "private", "application",
)
_AI_SCAN_EXCLUDE_CATEGORIES = ("staff", "admin", "owner", "mod", "log", "private")


def _ai_scan_targets(guild):
    out = []
    for ch in guild.channels:
        if not isinstance(ch, discord.TextChannel):
            continue
        cname = ai_compact(ch.name)
        if any(h in cname for h in _AI_SCAN_EXCLUDE_HINTS):
            continue
        cat = ai_compact(ch.category.name) if getattr(ch, "category", None) else ""
        if any(h in cat for h in _AI_SCAN_EXCLUDE_CATEGORIES):
            continue
        try:
            default_perm = ch.permissions_for(guild.default_role).send_messages
            if not default_perm:
                role_allowed = any(
                    o.send_messages is True
                    for target, o in ch.overwrites.items()
                    if isinstance(target, discord.Role) and not target.is_default()
                )
                if not role_allowed:
                    continue
        except Exception:
            pass
        out.append(ch)
    return out


async def _apply_ai_scan_verdict(client, guild, channel, messages, item):
    mid = str(item.get("msg_id") or "")
    msg = next((m for m in messages if str(m.id) == mid), None)
    if msg is None:
        return
    if mid in _AI_SCAN_HANDLED:
        return
    _AI_SCAN_HANDLED.add(mid)
    if len(_AI_SCAN_HANDLED) > 1000:
        _AI_SCAN_HANDLED.clear()
    sev = str(item.get("severity") or "medium").lower()
    if sev not in ("low", "medium", "high"):
        sev = "medium"
    action = str(item.get("action") or "review").lower()
    reason = str(item.get("reason") or "Inappropriate content")[:300]
    member = msg.author if isinstance(msg.author, discord.Member) else guild.get_member(msg.author.id)
    if member is None or getattr(member, "bot", False):
        return
    # Never delete/timeout staff or owner messages via AI scan.
    if _is_staff(member) or _is_ai_staff(member) or member.id == guild.owner_id:
        print(f"[AI-MOD] Skipped staff message from {member} in #{getattr(channel, 'name', channel)}", flush=True)
        return

    actionable = sev in ("high", "medium") or action in ("timeout", "delete_timeout", "delete")
    taken = []
    if actionable:
        result = await _apply_violation(
            msg,
            f"AI Moderation: {reason}",
            severity=("high" if sev == "high" else "normal"),
            source="AI Moderation",
            proof=(msg.content or "")[:500] or "(attachment only)",
        )
        if result is None:
            return
        seconds, label, count = result
        taken.append("Message deleted")
        if seconds > 0:
            taken.append(f"Timeout {label} (strike #{count})")
        else:
            taken.append(f"Warning (strike #{count})")
    else:
        # Low severity review-only flag: log but do not punish.
        embed = _mod_alert_embed(
            guild,
            title="AI Mod Report",
            color=0x1677FF,
            member=msg.author,
            reason=reason,
            action="Flagged for review",
            channel=channel,
            proof=(msg.content or "").strip()[:600] or "(attachment only)",
            jump_url=msg.jump_url,
            severity=sev,
            attachments=[a.url for a in msg.attachments][:3],
        )
        await _modlog(guild, embed)
        taken.append("Flagged for moderator review")

    # persist incident for AI questions ("kon gali de raha hai")
    try:
        incidents = STATE.setdefault("ai_incidents", [])
        incidents.append({
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "user_id": str(msg.author.id),
            "user": str(msg.author),
            "channel": f"#{channel.name}",
            "channel_id": str(channel.id),
            "message_id": str(msg.id),
            "reason": reason,
            "severity": sev,
            "action": "; ".join(taken),
            "content": (msg.content or "")[:300],
            "link": msg.jump_url,
        })
        if len(incidents) > 50:
            del incidents[:-50]
        save_state(STATE)
    except Exception as e:
        print(f"[!] Could not save AI incident: {e}", flush=True)
    # DM the owners (MCXSUPERX + RockSky1) — compact embed, no extra text
    if actionable:
        try:
            embed = _mod_alert_embed(
                guild,
                title="AI Mod Report",
                color=0xEF4444 if sev == "high" else 0xF59E0B,
                member=msg.author,
                reason=reason,
                action=" • ".join(taken),
                channel=channel,
                proof=(msg.content or "").strip()[:600] or "(attachment only)",
                jump_url=msg.jump_url,
                severity=sev,
                attachments=[a.url for a in msg.attachments][:3],
            )
            for owner in _owner_members(guild):
                try:
                    await owner.send(embed=embed)
                except Exception:
                    pass
        except Exception:
            pass
    print(f"[AI-MOD] {sev.upper()} {msg.author} in #{channel.name}: {reason} -> {'; '.join(taken)}", flush=True)


async def _ai_chat_scanner(client):
    """Every 60s: scan new messages (text + images/GIFs) in member chat channels."""
    if not ai_configured():
        print("[!] AI chat scanner OFF (NVIDIA_API_KEY missing)", flush=True)
        return
    print("[+] AI chat scanner: ON (60s interval, vision enabled)", flush=True)
    await client.wait_until_ready()
    while not client.is_closed():
        try:
            guild = client.get_guild(GUILD_ID)
            if guild:
                for ch in _ai_scan_targets(guild):
                    try:
                        last = _AI_SCAN_LAST.get(ch.id)
                        if last is None:
                            latest = [m async for m in ch.history(limit=1)]
                            _AI_SCAN_LAST[ch.id] = int(latest[0].id) if latest else 0
                            continue
                        kwargs = {"limit": 100}
                        if last:
                            kwargs["after"] = discord.Object(id=last)
                        fetched = [m async for m in ch.history(**kwargs)]
                        if fetched:
                            _AI_SCAN_LAST[ch.id] = max(int(m.id) for m in fetched)
                        human = [
                            m for m in fetched
                            if not m.author.bot and ((m.content or "").strip() or m.attachments)
                        ]
                        if not human:
                            continue
                        flagged = await analyze_messages_for_moderation(guild, ch, human)
                        for item in flagged[:10]:
                            await _apply_ai_scan_verdict(client, guild, ch, human, item)
                    except Exception as e:
                        print(f"[!] AI scan error in #{getattr(ch, 'name', ch)}: {e}", flush=True)
        except Exception as e:
            print(f"[!] AI scanner loop error: {e}", flush=True)
        await asyncio.sleep(60)


# ---------------------------------------------------------------------------
# Invite tracker
# ---------------------------------------------------------------------------
def _inv_root() -> dict:
    d = STATE.setdefault("invite_tracker", {})
    if not isinstance(d, dict):
        d = {"users": {}, "member_inviter": {}, "invite_cache": {}}
        STATE["invite_tracker"] = d
    for k in ("users", "member_inviter", "invite_cache"):
        if not isinstance(d.get(k), dict):
            d[k] = {}
    return d


def _inv_emoji(guild, name: str, fallback: str = "📨") -> str:
    if guild is not None:
        for e in getattr(guild, "emojis", []):
            if e.name == name:
                return f"<{'a' if e.animated else ''}:{e.name}:{e.id}>"
    return fallback


def _inv_partial(guild, name: str):
    if guild is None:
        return None
    for e in getattr(guild, "emojis", []):
        if e.name == name:
            try:
                return discord.PartialEmoji(name=e.name, id=e.id, animated=e.animated)
            except Exception:
                return None
    return None


def _inv_user_stats(uid) -> dict:
    d = _inv_root()["users"].get(str(uid)) or {}
    if not isinstance(d, dict):
        d = {}
    total = int(d.get("total", 0))
    fake = int(d.get("fake", 0))
    left = int(d.get("left", 0))
    real = int(d.get("real", 0))
    # Past joins reconstructed from Discord invite uses count as real unless left/fake known.
    real = max(real, total - left - fake, 0)
    return {
        "total": total,
        "real": real,
        "fake": fake,
        "left": left,
    }


async def _invite_snapshot(guild, *, reconcile: bool = False):
    try:
        invites = await guild.invites()
    except Exception as e:
        print(f"[!] Invite snapshot failed: {e}", flush=True)
        return
    root = _inv_root()
    cache = root["invite_cache"]
    current = set()
    uses_by_inviter: dict[str, int] = {}
    for inv in invites:
        current.add(inv.code)
        inviter_id = str(inv.inviter.id) if inv.inviter else (cache.get(inv.code) or {}).get("inviter", "")
        uses = int(inv.uses or 0)
        cache[inv.code] = {
            "uses": uses,
            "inviter": inviter_id,
            "code": inv.code,
            "max_age": getattr(inv, "max_age", 0),
            "created_at": inv.created_at.isoformat() if getattr(inv, "created_at", None) else None,
        }
        if inviter_id:
            uses_by_inviter[inviter_id] = uses_by_inviter.get(inviter_id, 0) + uses
    for code in list(cache):
        if code not in current:
            cache.pop(code, None)
    # Full past counts: Discord's invite uses tell total joins ever through active links.
    for inviter_id, uses in uses_by_inviter.items():
        st = root["users"].setdefault(inviter_id, {"total": 0, "real": 0, "left": 0, "fake": 0})
        st["total"] = max(int(st.get("total", 0)), uses)
        st["real"] = max(int(st.get("real", 0)), int(st["total"]) - int(st.get("left", 0)) - int(st.get("fake", 0)))
    # Reconcile members who left while bot was offline (only on startup explicitly).
    if reconcile:
        try:
            if not LIMITED:
                present = {str(m.id) for m in guild.members}
                for mid, uid in list(root["member_inviter"].items()):
                    if mid not in present:
                        root["member_inviter"].pop(mid, None)
                        st = root["users"].setdefault(str(uid), {"total": 0, "real": 0, "left": 0, "fake": 0})
                        st["real"] = max(0, int(st.get("real", 0)) - 1)
                        st["left"] = int(st.get("left", 0)) + 1
        except Exception:
            pass
    save_state(STATE)


async def _track_invite_join(member):
    guild = member.guild
    try:
        invites = await guild.invites()
    except Exception as e:
        print(f"[!] Invite join tracking failed (guild.invites): {e}", flush=True)
        return
    root = _inv_root()
    cache = root["invite_cache"]
    used = None
    best_delta = 0
    current_codes = set()
    for inv in invites:
        current_codes.add(inv.code)
        old = cache.get(inv.code) or {}
        old_uses = int(old.get("uses", inv.uses))
        delta = inv.uses - old_uses
        if delta > best_delta:
            best_delta = delta
            used = (inv, delta)
        cache[inv.code] = {
            "uses": inv.uses,
            "inviter": str(inv.inviter.id) if inv.inviter else old.get("inviter", ""),
        }
    for code in list(cache):
        if code not in current_codes:
            cache.pop(code, None)
    if used:
        inv, delta = used
        inviter = inv.inviter
        if inviter and not inviter.bot and inviter.id != member.id:
            uid = str(inviter.id)
            st = root["users"].setdefault(uid, {"total": 0, "real": 0, "left": 0, "fake": 0})
            # Track each actual join once; multiple delta is still real joins, not fake.
            joins = max(1, delta)
            st["total"] = int(st.get("total", 0)) + joins
            age_days = None
            try:
                if getattr(member, "created_at", None):
                    age_days = (datetime.datetime.now(datetime.timezone.utc) - member.created_at).total_seconds() / 86400
            except Exception:
                age_days = None
            if age_days is not None and age_days < 7:
                st["fake"] = int(st.get("fake", 0)) + joins
            else:
                st["real"] = int(st.get("real", 0)) + joins
            root["member_inviter"][str(member.id)] = uid
            print(f"[+] Invite tracked: {member} joined via {inviter} ({inv.code}, delta={delta})", flush=True)
    save_state(STATE)


def _track_invite_leave(member):
    root = _inv_root()
    uid = root["member_inviter"].pop(str(member.id), None)
    if not uid:
        return
    st = root["users"].setdefault(uid, {"total": 0, "real": 0, "left": 0, "fake": 0})
    st["real"] = max(0, int(st.get("real", 0)) - 1)
    st["left"] = int(st.get("left", 0)) + 1
    save_state(STATE)
    print(f"[+] Invite leave tracked: {member} (inviter {uid})", flush=True)


async def _invite_user_embed(guild, user: discord.Member, live_invites=None) -> discord.Embed:
    uid = str(user.id)
    st = _inv_user_stats(uid)
    root = _inv_root()
    inv_total = _inv_emoji(guild, "inv_total", "📨")
    inv_real = _inv_emoji(guild, "inv_real", "✅")
    inv_fake = _inv_emoji(guild, "inv_fake", "⚠️")
    inv_left = _inv_emoji(guild, "inv_left", "🚪")
    inv_active = _inv_emoji(guild, "inv_active", "🔥")
    inv_top = _inv_emoji(guild, "inv_top", "🏆")

    active_members = []
    for mid, iid in root["member_inviter"].items():
        if iid != uid:
            continue
        m = guild.get_member(int(mid))
        if m is not None:
            active_members.append(m)
    active_members.sort(key=lambda m: (getattr(m, "joined_at", None) is None, getattr(m, "joined_at", None)))
    member_lines = [f"• {m.mention} (`{m.name}`)" for m in active_members[:12]]
    if len(active_members) > 12:
        member_lines.append(f"• … +{len(active_members) - 12} more")

    active_codes = []
    if live_invites is not None:
        for inv in live_invites:
            try:
                if inv.inviter and inv.inviter.id == user.id:
                    active_codes.append(f"`discord.gg/{inv.code}` — `{inv.uses}` use(s)")
            except Exception:
                continue
    else:
        uid_s = str(user.id)
        for code, info in (root.get("invite_cache") or {}).items():
            if str(info.get("inviter") or "") == uid_s:
                active_codes.append(f"`discord.gg/{code}` — `{int(info.get('uses', 0))}` use(s)")

    active_value = ""
    if active_codes:
        active_value += "**Active Invite Links:**\n" + "\n".join(active_codes[:8]) + "\n\n"
    if member_lines:
        active_value += "**Currently Joined Members:**\n" + "\n".join(member_lines)
    if not active_value:
        active_value = "Abhi koi active invite nahi hai."

    embed = discord.Embed(
        description=f"{inv_active} **Active Invites — {user.mention}**\n{active_value}"[:4000],
        color=0x2F7CF6,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_author(name=f"Invite Tracker • {user.name}", icon_url=user.display_avatar.url)
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name=f"{inv_total} Total Invites", value=f"**{st['total']}**", inline=True)
    embed.add_field(name=f"{inv_real} Real Invites", value=f"**{st['real']}**", inline=True)
    embed.add_field(name=f"{inv_fake} Fake Invites", value=f"**{st['fake']}**", inline=True)
    embed.add_field(name=f"{inv_left} Left Invites", value=f"**{st['left']}**", inline=True)
    embed.set_footer(text="McxBot AI • Powered By RockSky1")
    return embed


def _invite_leaderboard_data(guild):
    root = _inv_root()
    rows = []
    for uid, st in list(root["users"].items()):
        if not isinstance(st, dict):
            continue
        member = guild.get_member(int(uid)) if str(uid).isdigit() else None
        stats = _inv_user_stats(uid)
        total = stats["total"]
        real = stats["real"]
        fake = stats["fake"]
        left = stats["left"]
        if total + real + fake + left <= 0 and member is None:
            continue
        rows.append({"user": member, "uid": str(uid), "total": total, "real": real, "fake": fake, "left": left})
    rows.sort(key=lambda r: (-r["real"], -r["total"], -r["left"], r["uid"]))
    return rows


def _invite_leaderboard_pages(guild, per_page: int = 8):
    rows = _invite_leaderboard_data(guild)
    inv_total = _inv_emoji(guild, "inv_total", "📨")
    inv_real = _inv_emoji(guild, "inv_real", "✅")
    inv_fake = _inv_emoji(guild, "inv_fake", "⚠️")
    inv_left = _inv_emoji(guild, "inv_left", "🚪")
    inv_top = _inv_emoji(guild, "inv_top", "🏆")
    medals = {0: "🥇", 1: "🥈", 2: "🥉"}
    pages = []
    if not rows:
        emb = discord.Embed(
            title=f"{inv_top} Invite Leaderboard",
            description="Abhi tak koi invite track nahi hua. Members join hone ke baad yahan leaderboard dikhega.",
            color=0xFACC15,
        )
        emb.set_footer(text="McxBot AI • Powered By RockSky1")
        return [emb]
    total_pages = (len(rows) + per_page - 1) // per_page
    for p in range(total_pages):
        chunk = rows[p * per_page:(p + 1) * per_page]
        lines = []
        for i, r in enumerate(chunk):
            rank = p * per_page + i
            medal = medals.get(rank, f"`#{rank + 1}`")
            who = r["user"].mention if r["user"] else f"`{r['uid']}`"
            lines.append(
                f"{medal} {who}\n"
                f"   {inv_real} **{r['real']}** Real  •  {inv_total} **{r['total']}** Total  •  "
                f"{inv_fake} **{r['fake']}** Fake  •  {inv_left} **{r['left']}** Left"
            )
        emb = discord.Embed(
            title=f"{inv_top} Invite Leaderboard",
            description="\n\n".join(lines)[:4000],
            color=0xFACC15,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_footer(text=f"McxBot AI • Powered By RockSky1 • Page {p + 1}/{total_pages}")
        pages.append(emb)
    return pages


class InviteLeaderboardView(discord.ui.View):
    def __init__(self, pages, guild):
        super().__init__(timeout=240)
        self.pages = pages
        self.index = 0
        prev_btn = discord.ui.Button(label="Previous", style=discord.ButtonStyle.secondary)
        next_btn = discord.ui.Button(label="Next", style=discord.ButtonStyle.primary)
        pe = _inv_partial(guild, "inv_prev")
        ne = _inv_partial(guild, "inv_next")
        if pe is not None:
            prev_btn.emoji = pe
        else:
            prev_btn.emoji = "◀️"
        if ne is not None:
            next_btn.emoji = ne
        else:
            next_btn.emoji = "▶️"
        prev_btn.callback = self._prev
        next_btn.callback = self._next
        self.prev_btn = prev_btn
        self.next_btn = next_btn
        self.add_item(prev_btn)
        self.add_item(next_btn)
        self._refresh()

    def _refresh(self):
        self.prev_btn.disabled = self.index <= 0
        self.next_btn.disabled = self.index >= len(self.pages) - 1

    async def _prev(self, interaction: discord.Interaction):
        if self.index > 0:
            self.index -= 1
            self._refresh()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    async def _next(self, interaction: discord.Interaction):
        if self.index < len(self.pages) - 1:
            self.index += 1
            self._refresh()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)


class InviteGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="invite", description="Invite tracker — apne/others invites aur leaderboard dekho")

    @app_commands.command(name="me", description="Apne total, real, fake aur left invites dekho")
    async def me(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("Ye command sirf server me chalegi.", ephemeral=True)
            return
        try:
            member = interaction.guild.get_member(interaction.user.id) or interaction.user
            embed = await _invite_user_embed(interaction.guild, member)
            await interaction.response.send_message(embed=embed)
        except Exception as e:
            import traceback; traceback.print_exc()
            msg = f"❌ Invite stats load nahi hue: {e}"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="user", description="Kisi user ke invites dekho")
    async def user_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if interaction.guild is None:
            await interaction.response.send_message("Ye command sirf server me chalegi.", ephemeral=True)
            return
        try:
            embed = await _invite_user_embed(interaction.guild, user)
            await interaction.response.send_message(embed=embed)
        except Exception as e:
            import traceback; traceback.print_exc()
            msg = f"❌ Invite stats load nahi hue: {e}"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="lb", description="Invite leaderboard (Next / Previous buttons)")
    async def lb(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message("Ye command sirf server me chalegi.", ephemeral=True)
            return
        try:
            pages = _invite_leaderboard_pages(interaction.guild)
            view = InviteLeaderboardView(pages, interaction.guild) if len(pages) > 1 else None
            await interaction.response.send_message(embed=pages[0], view=view)
        except Exception as e:
            import traceback; traceback.print_exc()
            msg = f"❌ Invite leaderboard load nahi hui: {e}"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="refresh", description="Invite cache turant refresh karo (staff only)")
    async def refresh_cmd(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "manage_guild"):
            await interaction.response.send_message("❌ Sirf staff invite cache refresh kar sakta hai.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await _invite_snapshot(guild)
        emb = discord.Embed(description="✅ Invite cache refresh ho gaya — past + realtime counts updated.", color=0x22C55E)
        emb.set_footer(text="McxBot AI • Powered By RockSky1")
        await interaction.followup.send(embed=emb, ephemeral=True)


# ---------------------------------------------------------------------------
# Shared helpers for extra features
# ---------------------------------------------------------------------------
def _http_get_json(url: str, timeout: int = 15):
    req = urllib.request.Request(
        url, headers={"User-Agent": "McxBot/1.0 (MCXSUPERX Discord Bot)"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _clean_footer(guild=None, extra: str = "") -> str:
    base = "McxBot AI • Powered By RockSky1"
    return f"{base} • {extra}" if extra else base


def _staff_member(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        return None
    m = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
    return m


def _has_perm(member, *names) -> bool:
    if member is None:
        return False
    perms = getattr(member, "guild_permissions", None)
    if perms is None:
        return False
    if getattr(perms, "administrator", False):
        return True
    return any(bool(getattr(perms, n, False)) for n in names)


def _can_manage_mod(member, perm: str) -> bool:
    if member is None:
        return False
    if member.id == getattr(member.guild, "owner_id", None):
        return True
    if _is_ai_staff(member):
        return True
    return _has_perm(member, perm)


def _can_act_on(interaction: discord.Interaction, target: discord.Member):
    guild = interaction.guild
    actor = _staff_member(interaction)
    if actor is None or guild is None:
        return False, "Ye command sirf server me chalegi."
    if target is None:
        return False, "User nahi mila."
    if target.id == guild.owner_id:
        return False, "Server owner par action nahi le sakte."
    if target.id == actor.id:
        return False, "Khud par action nahi le sakte."
    if target.id == interaction.client.user.id:
        return False, "Bot par action nahi le sakte."
    if getattr(target, "top_role", None) and getattr(actor, "top_role", None):
        if actor.id != guild.owner_id and actor.top_role.position <= target.top_role.position:
            return False, "Is user ka role aapke role se upar ya barabar hai."
    me = guild.me
    if me and target.top_role and me.top_role.position <= target.top_role.position:
        return False, "Bot ka role is user ke role se neeche hai, pehle bot role upar karo."
    return True, ""


def _parse_duration(text: str):
    """Parse 30s / 10m / 2h / 1d style duration -> seconds or None."""
    if not text:
        return None
    m = re.fullmatch(r"\s*(\d+)\s*([smhdw])\s*", str(text).lower())
    if not m:
        return None
    n = int(m.group(1))
    unit = m.group(2)
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    seconds = n * mult
    if seconds <= 0:
        return None
    return seconds


def _fmt_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        h, rem = divmod(seconds, 3600)
        m = rem // 60
        return f"{h}h {m}m" if m else f"{h}h"
    d, rem = divmod(seconds, 86400)
    h = rem // 3600
    return f"{d}d {h}h" if h else f"{d}d"


# ---------------------------------------------------------------------------
# Minecraft Lookup (Java + Bedrock + Server status)
# ---------------------------------------------------------------------------
def _java_uuid_dashed(raw: str) -> str:
    raw = (raw or "").replace("-", "")
    if len(raw) != 32:
        return raw
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


def _mc_fetch_java(username: str):
    url = "https://api.mojang.com/users/profiles/minecraft/" + urllib.parse.quote(username)
    return _http_get_json(url)


def _mc_fetch_bedrock(gamertag: str):
    xuid_url = "https://api.geysermc.org/v2/xbox/xuid/" + urllib.parse.quote(gamertag)
    xdata = _http_get_json(xuid_url)
    xuid = str(xdata.get("xuid") or "").strip()
    if not xuid:
        raise ValueError("XUID not found")
    name = gamertag
    try:
        gdata = _http_get_json("https://api.geysermc.org/v2/xbox/gamertag/" + xuid)
        name = gdata.get("gamertag") or gamertag
    except Exception:
        pass
    return {"gamertag": name, "xuid": xuid}


def _mc_fetch_server(address: str, edition: str):
    base = "https://api.mcsrvstat.us"
    if edition == "bedrock":
        url = f"{base}/bedrock/3/{urllib.parse.quote(address)}"
    else:
        url = f"{base}/3/{urllib.parse.quote(address)}"
    return _http_get_json(url)


class MinecraftGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="mc", description="Minecraft lookup — Java, Bedrock aur server status")

    @app_commands.command(name="java", description="Minecraft Java player profile lookup")
    @app_commands.describe(username="Minecraft Java username (IGN)")
    async def java_cmd(self, interaction: discord.Interaction, username: str):
        await interaction.response.defer()
        guild = interaction.guild
        username = username.strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{1,16}", username):
            await interaction.followup.send("❌ Valid Java username do (1-16 letters/numbers/underscore).", ephemeral=True)
            return
        try:
            data = await asyncio.to_thread(_mc_fetch_java, username)
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                data = None
            else:
                await interaction.followup.send(f"❌ Mojang API error (HTTP {e.code}). Thodi der baad try karo.", ephemeral=True)
                return
        except Exception as e:
            await interaction.followup.send(f"❌ Mojang API reach nahi hua: {e}", ephemeral=True)
            return
        if not data or not data.get("id"):
            embed = discord.Embed(
                title="❌ Java Player Not Found",
                description=f"`{username}` naam ka koi Minecraft Java account nahi mila.",
                color=0xEF4444,
            )
            embed.set_footer(text=_clean_footer(guild))
            await interaction.followup.send(embed=embed)
            return
        name = data.get("name") or username
        uuid_raw = data.get("id")
        uuid = _java_uuid_dashed(uuid_raw)
        avatar = f"https://mc-heads.net/avatar/{uuid_raw}/256"
        body = f"https://mc-heads.net/body/{uuid_raw}/256"
        verified = _inv_emoji(guild, "a_verified", "✅")
        link_ic = _inv_emoji(guild, "a_link", "🔗")
        embed = discord.Embed(
            title=f"{verified} Java Player Lookup",
            description=f"**{name}**\n{link_ic} [NameMC Profile](https://namemc.com/profile/{uuid_raw})",
            color=0x2F7CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_author(name="Minecraft Lookup • Java", icon_url=avatar)
        embed.set_thumbnail(url=avatar)
        embed.add_field(name="Username", value=f"`{name}`", inline=True)
        embed.add_field(name="Edition", value="`Java`", inline=True)
        embed.add_field(name="UUID", value=f"`{uuid}`", inline=False)
        embed.set_image(url=body)
        embed.set_footer(text=_clean_footer(guild, "Mojang API • mc-heads.net"))
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="NameMC", style=discord.ButtonStyle.link, url=f"https://namemc.com/profile/{uuid_raw}"))
        view.add_item(discord.ui.Button(label="Skin Download", style=discord.ButtonStyle.link, url=f"https://mc-heads.net/download/{uuid_raw}"))
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="bedrock", description="Minecraft Bedrock (Xbox gamertag) player lookup")
    @app_commands.describe(gamertag="Bedrock Xbox gamertag")
    async def bedrock_cmd(self, interaction: discord.Interaction, gamertag: str):
        await interaction.response.defer()
        guild = interaction.guild
        gamertag = gamertag.strip()
        if not gamertag or len(gamertag) > 32:
            await interaction.followup.send("❌ Valid Xbox gamertag do.", ephemeral=True)
            return
        try:
            data = await asyncio.to_thread(_mc_fetch_bedrock, gamertag)
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                data = None
            else:
                await interaction.followup.send(f"❌ Geyser API error (HTTP {e.code}). Thodi der baad try karo.", ephemeral=True)
                return
        except Exception as e:
            await interaction.followup.send(f"❌ Geyser API reach nahi hua ya gamertag nahi mila: {e}", ephemeral=True)
            return
        if not data:
            embed = discord.Embed(
                title="❌ Bedrock Player Not Found",
                description=f"`{gamertag}` gamertag ka koi Bedrock/Xbox account nahi mila.",
                color=0xEF4444,
            )
            embed.set_footer(text=_clean_footer(guild))
            await interaction.followup.send(embed=embed)
            return
        name = data["gamertag"]
        xuid = data["xuid"]
        verified = _inv_emoji(guild, "a_verified", "✅")
        link_ic = _inv_emoji(guild, "a_link", "🔗")
        xbox_url = "https://www.xbox.com/play/user/" + urllib.parse.quote(name)
        embed = discord.Embed(
            title=f"{verified} Bedrock Player Lookup",
            description=f"**{name}**\n{link_ic} [Xbox Profile]({xbox_url})",
            color=0x22C55E,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_author(name="Minecraft Lookup • Bedrock")
        embed.add_field(name="Gamertag", value=f"`{name}`", inline=True)
        embed.add_field(name="Edition", value="`Bedrock`", inline=True)
        embed.add_field(name="XUID", value=f"`{xuid}`", inline=False)
        embed.set_footer(text=_clean_footer(guild, "GeyserMC API"))
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Xbox Profile", style=discord.ButtonStyle.link, url=xbox_url))
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="server", description="Minecraft server status check (Java/Bedrock)")
    @app_commands.describe(address="Server IP ya domain (jaise play.example.com)", edition="Edition: java ya bedrock")
    @app_commands.choices(edition=[
        app_commands.Choice(name="Java", value="java"),
        app_commands.Choice(name="Bedrock", value="bedrock"),
    ])
    async def server_cmd(self, interaction: discord.Interaction, address: str, edition: Optional[app_commands.Choice[str]] = None):
        await interaction.response.defer()
        guild = interaction.guild
        edition_val = (edition.value if edition else "java")
        address = address.strip()
        if not address or " " in address:
            await interaction.followup.send("❌ Valid server address do (jaise `play.example.com`).", ephemeral=True)
            return
        try:
            data = await asyncio.to_thread(_mc_fetch_server, address, edition_val)
        except Exception as e:
            await interaction.followup.send(f"❌ Server status fetch nahi hua: {e}", ephemeral=True)
            return
        E = lambda n, d: _inv_emoji(guild, n, d)
        link_ic = E("a_link", "🔗")
        check_ic = E("a_verified", "✅")
        bolt_ic = E("a_bolt", "⚡")
        edition_txt = edition_val.title()
        page_url = f"https://mcsrvstat.us/{'bedrock/' if edition_val == 'bedrock' else ''}server/{urllib.parse.quote(address)}"

        def _server_view():
            view = discord.ui.View()
            copy_btn = discord.ui.Button(label="Copy IP", style=discord.ButtonStyle.secondary)
            em = _inv_partial(guild, "a_link") or _inv_partial(guild, "inv_total")
            if em is not None:
                copy_btn.emoji = em
            async def _copy_ip(inter: discord.Interaction):
                await inter.response.send_message(
                    f"📋 **Server IP copied:**\n```\n{address}\n```",
                    ephemeral=True,
                )
            copy_btn.callback = _copy_ip
            view.add_item(copy_btn)
            view.add_item(discord.ui.Button(label="Server Page", style=discord.ButtonStyle.link, url=page_url))
            return view

        if not data or not data.get("online"):
            emb = discord.Embed(
                title="🔴 𝐒𝐄𝐑𝐕𝐄𝐑 𝐎𝐅𝐅𝐋𝐈𝐍𝐄",
                description=(
                    f"**{address}** • `{edition_txt}`\n\n"
                    "Server abhi offline hai ya reachable nahi hai.\n"
                    f"{link_ic} Thodi der baad dobara check karo."
                ),
                color=0xEF4444,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="Minecraft Server Status", icon_url=_ai_brand_icon())
            emb.set_footer(text=_clean_footer(guild, "mcsrvstat.us"))
            await interaction.followup.send(embed=emb, view=_server_view())
            return

        players = data.get("players") or {}
        online = int(players.get("online", 0) or 0)
        maxp = int(players.get("max", 0) or 0)
        version = str(data.get("version") or "Unknown")[:40]
        motd = ""
        try:
            clean = [str(x).strip() for x in ((data.get("motd") or {}).get("clean") or []) if str(x).strip()]
            motd = " • ".join(clean)[:140]
        except Exception:
            motd = ""

        pct = int((online / maxp) * 100) if maxp > 0 else 0
        pct = max(0, min(100, pct))
        filled = int(round(pct / 10))
        bar = "█" * filled + "░" * (10 - filled)

        lines = [f"**{address}** • `{edition_txt}`"]
        if motd:
            lines += ["", f"> {motd}"]
        emb = discord.Embed(
            title=f"🟢 𝐒𝐄𝐑𝐕𝐄𝐑 𝐎𝐍𝐋𝐈𝐍𝐄 {check_ic}",
            description="\n".join(lines),
            color=0x22C55E,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="Minecraft Server Status", icon_url=_ai_brand_icon())
        emb.add_field(
            name=f"{bolt_ic} Players",
            value=f"**{online}** / `{maxp}`\n`{bar}` **{pct}%**",
            inline=True,
        )
        emb.add_field(name="⚙️ Version", value=f"`{version}`", inline=True)
        emb.add_field(name="🎮 Edition", value=f"`{edition_txt}`", inline=True)
        icon_file = None
        try:
            icon_b64 = data.get("icon")
            if isinstance(icon_b64, str) and icon_b64:
                import base64
                raw = icon_b64.split(",", 1)[-1]
                png = base64.b64decode(raw)
                icon_file = discord.File(io.BytesIO(png), filename="server-icon.png")
                emb.set_thumbnail(url="attachment://server-icon.png")
        except Exception:
            icon_file = None
        emb.set_footer(text=_clean_footer(guild, "mcsrvstat.us • Live status"))
        view = _server_view()
        if icon_file is not None:
            await interaction.followup.send(embed=emb, file=icon_file, view=view)
        else:
            await interaction.followup.send(embed=emb, view=view)


# ---------------------------------------------------------------------------
# XP / Level system
# ---------------------------------------------------------------------------
XP_COOLDOWN = 45
LEVEL_EXCLUDE_HINTS = (
    "modlog", "botcommand", "rules", "announcement", "boost", "welcome", "ticket",
    "owner", "admin", "staff", "log", "private", "ticketlog",
)
LEVEL_EXCLUDE_CATEGORIES = ("staff", "admin", "owner", "mod", "log", "private", "ticket")
POSITIVE_WORDS = {
    "thanks", "thank", "thankyou", "welcome", "nice", "good", "great", "awesome", "amazing",
    "helpful", "love", "gg", "congrats", "congratulations", "shabash", "badhiya", "mast",
    "op", "cool", "sahi", "accha", "acha", "best", "epic", "legend", "bro", "bhai",
    "dhanyavad", "shukriya", "respect", "proud", "fire", "goated",
}
_level_last_save = 0.0


def _level_root() -> dict:
    d = STATE.setdefault("levels", {})
    d.setdefault("users", {})
    return d


def _level_from_xp(xp: int):
    xp = max(0, int(xp))
    level = 0
    need = 100
    remaining = xp
    while remaining >= need and level < 500:
        remaining -= need
        level += 1
        need = 100 + level * 50
    return level, remaining, need


def _level_user_stats(uid) -> dict:
    rec = _level_root()["users"].get(str(uid)) or {}
    return {"xp": int(rec.get("xp", 0)), "messages": int(rec.get("messages", 0))}


def _level_rank(guild, uid):
    rows = []
    for k, rec in _level_root()["users"].items():
        rows.append((int(rec.get("xp", 0)), str(k)))
    rows.sort(key=lambda r: (-r[0], r[1]))
    rank = 1
    for i, (_, k) in enumerate(rows):
        if k == str(uid):
            rank = i + 1
            break
    else:
        rank = len(rows) + 1
    return rank, max(1, len(rows))


def _level_message_xp(message: discord.Message) -> int:
    content = (message.content or "").strip()
    if len(content) < 4:
        return 0
    if content.startswith(("/", "!", ".", "?", "-")):
        return 0
    low = content.lower()
    words = re.findall(r"[a-zA-Z\u0900-\u097F]+", low)
    if not words:
        return 0
    xp = random.randint(5, 9)
    if len(words) >= 6:
        xp += 2
    if len(words) >= 14:
        xp += 3
    if any(w in POSITIVE_WORDS for w in words):
        xp += 3
    if "?" in content:
        xp += 1
    if len(content) >= 25:
        xp += 1
    if message.attachments:
        xp += 1
    if content.isupper() and len(content) > 12:
        xp = max(3, xp - 3)
    if re.search(r"(.)\1{4,}", content):
        xp = max(3, xp - 3)
    return xp


async def _send_level_up(channel, member, level, xp_in, need):
    guild = channel.guild
    E = lambda n, d: _inv_emoji(guild, n, d)
    milestone = level > 0 and level % 5 == 0
    if milestone:
        title = f"{E('al_party', '🎉')} 𝐌𝐄𝐆𝐀 𝐋𝐄𝐕𝐄𝐋 𝐔𝐏 {E('heart_rainbow', '💖')} {E('al_party', '🎉')}"
        desc = (
            f"{member.mention} just reached **Level {level}**! {E('steve_dance', '🕺')}\n"
            f"**What a milestone!** Keep the momentum going {E('a_verified', '✅')}\n\n"
            f"**{xp_in}/{need} XP** to the next level."
        )
        color = 0xF59E0B
    else:
        title = f"{E('a_arrived', '✨')} 𝐋𝐄𝐕𝐄𝐋 𝐔𝐏"
        desc = (
            f"{member.mention} reached **Level {level}** {E('a_verified', '✅')}\n"
            f"**{xp_in}/{need} XP** to the next level."
        )
        color = 0x2F7CF6
    emb = discord.Embed(
        title=title,
        description=desc,
        color=color,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_thumbnail(url=member.display_avatar.url)
    emb.set_footer(text=_clean_footer(guild, "XP System"))
    try:
        await channel.send(
            content=member.mention if milestone else None,
            embed=emb,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
    except Exception as e:
        print(f"[!] level-up message failed: {e}", flush=True)


async def _handle_level_message(message: discord.Message):
    guild = message.guild
    if guild is None or guild.id != GUILD_ID:
        return
    member = message.author if isinstance(message.author, discord.Member) else guild.get_member(message.author.id)
    if member is None or member.bot:
        return
    cname = ai_compact(message.channel.name)
    if any(h in cname for h in LEVEL_EXCLUDE_HINTS):
        return
    cat = ai_compact(message.channel.category.name) if getattr(message.channel, "category", None) else ""
    if any(h in cat for h in LEVEL_EXCLUDE_CATEGORIES):
        return
    root = _level_root()
    uid = str(member.id)
    rec = root["users"].setdefault(uid, {"xp": 0, "messages": 0, "last_xp": 0})
    now = time.time()
    if now - float(rec.get("last_xp", 0)) < XP_COOLDOWN:
        return
    gain = _level_message_xp(message)
    if gain <= 0:
        return
    old_xp = int(rec.get("xp", 0))
    old_level, _, _ = _level_from_xp(old_xp)
    rec["last_xp"] = now
    rec["messages"] = int(rec.get("messages", 0)) + 1
    rec["xp"] = old_xp + gain
    new_level, xp_in, need = _level_from_xp(rec["xp"])
    save_state(STATE)
    if new_level > old_level:
        await _send_level_up(message.channel, member, new_level, xp_in, need)


async def _fetch_avatar_bytes(url: str):
    try:
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.get(url) as resp:
                if resp.status == 200:
                    return await resp.read()
    except Exception:
        pass
    return None


def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/system/fonts/Roboto-Bold.ttf" if bold else "/system/fonts/Roboto-Regular.ttf",
        "/system/fonts/RobotoCondensed-Bold.ttf" if bold else "/system/fonts/RobotoCondensed-Regular.ttf",
    ]
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _build_rank_card(display_name: str, avatar_bytes, level: int, xp_in: int, need: int,
                     rank: int, total: int, messages: int) -> io.BytesIO:
    from PIL import Image, ImageDraw, ImageOps
    W, H = 920, 280
    im = Image.new("RGB", (W, H), (11, 18, 38))
    draw = ImageDraw.Draw(im)
    # diagonal dark blue gradient
    for y in range(H):
        t = y / max(1, H - 1)
        r = int(11 + 12 * t)
        g = int(22 + 34 * t)
        b = int(52 + 115 * t)
        draw.line([(0, y), (W, y)], fill=(r, g, b))
    # subtle accent panel
    draw.rounded_rectangle((22, 22, W - 22, H - 22), radius=28, fill=(13, 22, 44), outline=(47, 124, 246), width=2)
    draw.rounded_rectangle((22, 22, 210, H - 22), radius=28, fill=(18, 32, 66))
    # avatar
    ax, ay, asz = 52, 64, 152
    try:
        avatar = Image.open(io.BytesIO(avatar_bytes or b"")).convert("RGBA")
        avatar = ImageOps.fit(avatar, (asz, asz), centering=(0.5, 0.5))
        mask = Image.new("L", (asz, asz), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, asz, asz), fill=255)
        ring = Image.new("RGBA", (asz + 12, asz + 12), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((0, 0, asz + 11, asz + 11), fill=(47, 124, 246, 255))
        im.paste(ring, (ax - 6, ay - 6), ring)
        im.paste(avatar, (ax, ay), mask)
    except Exception:
        draw.ellipse((ax, ay, ax + asz, ay + asz), fill=(47, 124, 246))
    font_bold = _load_font(44, bold=True)
    font_name = _load_font(34, bold=True)
    font_med = _load_font(22, bold=False)
    font_small = _load_font(18, bold=False)
    font_big = _load_font(38, bold=True)
    # rank badge
    draw.rounded_rectangle((W - 182, 44, W - 54, 112), radius=20, fill=(250, 204, 21))
    draw.text((W - 160, 60), f"#{rank}", font=_load_font(30, bold=True), fill=(15, 23, 42))
    draw.text((W - 160, 128), f"of {total}", font=font_small, fill=(148, 163, 184))
    # texts
    name = (display_name or "Member")[:24]
    draw.text((240, 54), name, font=font_name, fill=(241, 245, 249))
    draw.text((240, 104), f"LEVEL {level}", font=font_bold, fill=(96, 165, 250))
    draw.text((W - 340, 104), f"XP  {xp_in} / {need}", font=font_med, fill=(203, 213, 225))
    # progress bar
    bx, by, bw, bh = 240, 174, W - 300, 26
    draw.rounded_rectangle((bx, by, bx + bw, by + bh), radius=13, fill=(30, 41, 59))
    pct = max(0.0, min(1.0, (xp_in / need) if need else 0.0))
    fill_w = int(bw * pct)
    if fill_w > 4:
        draw.rounded_rectangle((bx, by, bx + fill_w, by + bh), radius=13, fill=(47, 124, 246))
    draw.text((bx, by + 42), f"{int(pct * 100)}% to Level {level + 1}", font=font_small, fill=(148, 163, 184))
    draw.text((W - 250, by + 42), f"{messages} messages", font=font_small, fill=(148, 163, 184))
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=True)
    out.seek(0)
    return out


def _level_leaderboard_pages(guild, per_page: int = 8):
    root = _level_root()
    rows = []
    for uid, rec in root["users"].items():
        xp = int(rec.get("xp", 0))
        member = guild.get_member(int(uid)) if str(uid).isdigit() else None
        if xp <= 0 and member is None:
            continue
        lvl, xp_in, need = _level_from_xp(xp)
        rows.append({"member": member, "uid": str(uid), "xp": xp, "level": lvl, "xp_in": xp_in, "need": need})
    rows.sort(key=lambda r: (-r["xp"], r["uid"]))
    if not rows:
        emb = discord.Embed(
            title="🏆 𝐗𝐏 𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃",
            description="No XP has been earned yet. Chat in the server to start leveling up!",
            color=0x2F7CF6,
        )
        emb.set_footer(text=_clean_footer(guild))
        return [emb]
    pages = []
    total_pages = (len(rows) + per_page - 1) // per_page
    medals = {0: "🥇", 1: "🥈", 2: "🥉"}
    for p in range(total_pages):
        lines = []
        for i, r in enumerate(rows[p * per_page:(p + 1) * per_page]):
            idx = p * per_page + i
            medal = medals.get(idx, f"`#{idx + 1}`")
            who = r["member"].mention if r["member"] else f"`{r['uid']}`"
            lines.append(
                f"{medal} {who} — **Level {r['level']}**\n"
                f"   `{r['xp']}` XP  •  `{r['xp_in']}/{r['need']}` next level"
            )
        emb = discord.Embed(
            title="🏆 𝐗𝐏 𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃",
            description="\n\n".join(lines)[:4000],
            color=0xFACC15,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_footer(text=_clean_footer(guild, f"Page {p + 1}/{total_pages}"))
        pages.append(emb)
    return pages


class LevelLeaderboardView(discord.ui.View):
    def __init__(self, pages, guild):
        super().__init__(timeout=240)
        self.pages = pages
        self.index = 0
        prev_btn = discord.ui.Button(label="Previous", style=discord.ButtonStyle.secondary)
        next_btn = discord.ui.Button(label="Next", style=discord.ButtonStyle.primary)
        pe = _inv_partial(guild, "inv_prev")
        ne = _inv_partial(guild, "inv_next")
        if pe is not None:
            prev_btn.emoji = pe
        else:
            prev_btn.emoji = "◀️"
        if ne is not None:
            next_btn.emoji = ne
        else:
            next_btn.emoji = "▶️"
        prev_btn.callback = self._prev
        next_btn.callback = self._next
        self.prev_btn = prev_btn
        self.next_btn = next_btn
        self.add_item(prev_btn)
        self.add_item(next_btn)
        self._refresh()

    def _refresh(self):
        self.prev_btn.disabled = self.index <= 0
        self.next_btn.disabled = self.index >= len(self.pages) - 1

    async def _prev(self, interaction: discord.Interaction):
        if self.index > 0:
            self.index -= 1
            self._refresh()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    async def _next(self, interaction: discord.Interaction):
        if self.index < len(self.pages) - 1:
            self.index += 1
            self._refresh()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)


def _xp_progress_bar(xp_in: int, need: int, width: int = 12):
    pct = max(0.0, min(1.0, (xp_in / need) if need else 0.0))
    filled = int(round(pct * width))
    return "█" * filled + "░" * (width - filled), int(round(pct * 100))


def _xp_sorted_rows(guild) -> list:
    root = _level_root()
    rows = []
    for uid, rec in root["users"].items():
        xp = int(rec.get("xp", 0))
        member = guild.get_member(int(uid)) if str(uid).isdigit() else None
        if xp <= 0 and member is None:
            continue
        lvl, xp_in, need = _level_from_xp(xp)
        rows.append({
            "member": member, "uid": str(uid), "xp": xp,
            "level": lvl, "xp_in": xp_in, "need": need,
            "messages": int(rec.get("messages", 0)),
        })
    rows.sort(key=lambda r: (-r["xp"], r["uid"]))
    return rows


def _xplb_embed(guild, caller, rows: list | None = None) -> discord.Embed:
    if rows is None:
        rows = _xp_sorted_rows(guild)
    E = lambda n, d: _inv_emoji(guild, n, d)
    top_ic = E("inv_top", "🏆")
    active_ic = E("inv_active", "🔥")
    if not rows:
        emb = discord.Embed(
            title=f"{top_ic} 𝐗𝐏 𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃",
            description="No XP has been earned yet.\nChat in the server to start gaining XP!",
            color=0x2F7CF6,
        )
        emb.set_footer(text=_clean_footer(guild, "Top 10 Leaderboard"))
        return emb

    top = rows[:10]
    caller_id = str(getattr(caller, "id", ""))
    caller_rank = None
    caller_row = None
    for i, r in enumerate(rows):
        if r["uid"] == caller_id:
            caller_rank = i + 1
            caller_row = r
            break

    def _name(r):
        if r["member"] is not None:
            return r["member"].display_name[:20]
        return f"User {r['uid'][-4:]}"

    medals = {0: "🥇", 1: "🥈", 2: "🥉"}
    lines = []
    for i, r in enumerate(top):
        rank_txt = medals.get(i, f"`#{i + 1}`")
        you = "  **◀ YOU**" if r["uid"] == caller_id else ""
        lines.append(
            f"{rank_txt} **{_name(r)}**  •  `Lv. {r['level']}`  •  `{r['xp']:,} XP`{you}"
        )
    desc = "\n".join(lines)
    if caller_rank is not None and caller_rank > 10 and caller_row is not None:
        desc += (
            "\n\n▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬\n"
            f"{active_ic} **𝐘𝐎𝐔𝐑 𝐑𝐀𝐍𝐊**\n"
            f"`#{caller_rank}` **{_name(caller_row)}**  •  `Lv. {caller_row['level']}`  •  `{caller_row['xp']:,} XP`"
        )
    emb = discord.Embed(
        title=f"{top_ic} 𝐗𝐏 𝐋𝐄𝐀𝐃𝐄𝐑𝐁𝐎𝐀𝐑𝐃",
        description=desc[:4000],
        color=0xFACC15,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_author(name="MCXSUPERX • XP System", icon_url=_ai_brand_icon())
    emb.add_field(name="Ranked By", value="Total XP", inline=True)
    emb.add_field(name="Players", value=f"`{len(rows)}`", inline=True)
    emb.add_field(name="Shown", value="`Top 10`", inline=True)
    if caller is not None:
        try:
            emb.set_thumbnail(url=caller.display_avatar.url)
        except Exception:
            pass
        if caller_rank is not None and caller_rank > 10 and caller_row is not None:
            emb.set_footer(
                text=f"Your Rank: #{caller_rank} • Level {caller_row['level']} • {caller_row['xp']:,} XP",
                icon_url=caller.display_avatar.url,
            )
        elif caller_rank is not None:
            emb.set_footer(
                text=f"You are in the Top 10 — Rank #{caller_rank} • {caller_row['xp']:,} XP",
                icon_url=caller.display_avatar.url,
            )
        else:
            emb.set_footer(text=_clean_footer(guild, "Ranked by total XP"))
    else:
        emb.set_footer(text=_clean_footer(guild, "Ranked by total XP"))
    return emb

class LevelGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="level", description="XP level system — leaderboard and management")

    @app_commands.command(name="lb", description="XP leaderboard with Next / Previous buttons")
    async def lb(self, interaction: discord.Interaction):
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("This command can only be used inside a server.", ephemeral=True)
            return
        pages = _level_leaderboard_pages(interaction.guild)
        view = LevelLeaderboardView(pages, interaction.guild) if len(pages) > 1 else None
        await interaction.followup.send(embed=pages[0], view=view)

    @app_commands.command(name="reset", description="Reset a member's XP and level (staff only)")
    async def reset_cmd(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        if interaction.guild is None:
            await interaction.followup.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not _can_manage_mod(_staff_member(interaction), "manage_messages"):
            await interaction.followup.send("❌ Only staff can reset XP.", ephemeral=True)
            return
        root = _level_root()
        root["users"].pop(str(user.id), None)
        save_state(STATE)
        emb = discord.Embed(description=f"✅ {user.mention}'s XP and level have been reset.", color=0x22C55E)
        emb.set_footer(text=_clean_footer(interaction.guild))
        await interaction.followup.send(embed=emb, ephemeral=True)


# ---------------------------------------------------------------------------
# Giveaways
# ---------------------------------------------------------------------------
_gv_runtime_views: dict[str, "GiveawayEnterView"] = {}


def _gv_root() -> dict:
    return STATE.setdefault("giveaways", {})


def _gv_embed(guild, gv: dict) -> discord.Embed:
    E = lambda n, d: _inv_emoji(guild, n, d)
    ended = bool(gv.get("ended"))
    entries = len(gv.get("entries") or [])
    end_ts = int(gv.get("end_at") or 0)
    if ended:
        winners = gv.get("winners") or []
        if winners:
            winner_txt = " • ".join(f"<@{w}>" for w in winners)
        else:
            winner_txt = "Koi valid entry nahi hui."
        emb = discord.Embed(
            title=f"{E('al_party', '🎉')} GIVEAWAY ENDED",
            description=(
                f"**Prize:** {gv.get('prize')}\n"
                f"**Winner(s):** {winner_txt}\n\n"
                f"{E('al_trophy', '🏆')} Congratulations!"
            ),
            color=0x22C55E,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
    else:
        role_txt = ""
        if gv.get("required_role_id"):
            role_txt = f"\n**Required Role:** <@&{gv['required_role_id']}>"
        emb = discord.Embed(
            title=f"{E('al_party', '🎉')} GIVEAWAY {E('al_party', '🎉')}",
            description=(
                f"{E('heart_rainbow', '💖')} **Prize:** {gv.get('prize')}\n\n"
                f"Click the **Enter** button below to join!\n"
                f"Winners: **{gv.get('winners', 1)}**{role_txt}"
            ),
            color=0xF59E0B,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
    emb.add_field(name="Hosted By", value=f"<@{gv.get('host_id')}>", inline=True)
    emb.add_field(name="Entries", value=f"**{entries}**", inline=True)
    if not ended:
        emb.add_field(name="Ends", value=f"<t:{end_ts}:R> (<t:{end_ts}:f>)", inline=False)
    emb.set_footer(text=_clean_footer(guild, f"Giveaway ID: {gv.get('id')}"))
    return emb


class GiveawayEnterView(discord.ui.View):
    def __init__(self, gid: str, guild=None):
        super().__init__(timeout=None)
        self.gid = str(gid)
        btn = discord.ui.Button(
            label="Enter Giveaway",
            style=discord.ButtonStyle.success,
            custom_id=f"mcx_gv_enter:{self.gid}",
        )
        em = _inv_partial(guild, "al_party") or _inv_partial(guild, "heart_rainbow")
        if em is not None:
            btn.emoji = em
        btn.callback = self._enter
        self.btn = btn
        self.add_item(btn)

    async def _enter(self, interaction: discord.Interaction):
        gv = _gv_root().get(self.gid)
        if not gv:
            await interaction.response.send_message("Ye giveaway ab exist nahi karta.", ephemeral=True)
            return
        if gv.get("ended"):
            await interaction.response.send_message("Ye giveaway khatam ho chuka hai.", ephemeral=True)
            return
        uid = str(interaction.user.id)
        entries = gv.setdefault("entries", [])
        req = gv.get("required_role_id")
        if req and isinstance(interaction.user, discord.Member):
            if not any(str(r.id) == str(req) for r in interaction.user.roles):
                await interaction.response.send_message(f"❌ Is giveaway me enter karne ke liye <@&{req}> role chahiye.", ephemeral=True)
                return
        if uid in entries:
            entries.remove(uid)
            msg = "❌ Aapko giveaway se remove kar diya gaya."
        else:
            entries.append(uid)
            msg = "✅ Aap giveaway me enter ho gaye! Good luck 🍀"
        save_state(STATE)
        guild = interaction.guild
        try:
            await interaction.message.edit(embed=_gv_embed(guild, gv), view=self)
        except Exception:
            pass
        await interaction.response.send_message(msg, ephemeral=True)


class GiveawayGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="giveaway", description="Giveaway system — start, end, reroll, list")

    @app_commands.command(name="start", description="Naya giveaway start karo (staff only)")
    @app_commands.describe(
        channel="Kis channel me giveaway post karna hai",
        prize="Giveaway prize",
        duration="Duration jaise 10m, 2h, 1d",
        winners="Kitne winners chahiye",
        required_role="Optional required role",
    )
    async def start_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel,
                        prize: str, duration: str, winners: int = 1,
                        required_role: discord.Role = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        if not _can_manage_mod(_staff_member(interaction), "manage_messages"):
            await interaction.followup.send("❌ Sirf staff giveaway start kar sakta hai.", ephemeral=True)
            return
        seconds = _parse_duration(duration)
        if not seconds or seconds < 10 or seconds > 30 * 86400:
            await interaction.followup.send("❌ Duration format galat hai. Example: `10m`, `2h`, `1d` (10s se 30d tak).", ephemeral=True)
            return
        if winners < 1 or winners > 20:
            await interaction.followup.send("❌ Winners 1 se 20 ke beech hone chahiye.", ephemeral=True)
            return
        prize = prize.strip()[:200]
        if not prize:
            await interaction.followup.send("❌ Prize likho.", ephemeral=True)
            return
        gid = str(int(time.time() * 1000))[-10:]
        gv = {
            "id": gid,
            "guild_id": str(guild.id),
            "channel_id": str(channel.id),
            "message_id": None,
            "prize": prize,
            "winners": int(winners),
            "host_id": str(interaction.user.id),
            "end_at": time.time() + seconds,
            "entries": [],
            "ended": False,
            "required_role_id": str(required_role.id) if required_role else None,
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        view = GiveawayEnterView(gid, guild)
        try:
            msg = await channel.send(embed=_gv_embed(guild, gv), view=view)
        except Exception as e:
            await interaction.followup.send(f"❌ Giveaway post nahi hua: {e}", ephemeral=True)
            return
        gv["message_id"] = str(msg.id)
        _gv_root()[gid] = gv
        save_state(STATE)
        _gv_runtime_views[gid] = view
        try:
            interaction.client.add_view(view)
        except Exception:
            pass
        emb = discord.Embed(
            description=f"✅ Giveaway start ho gaya {channel.mention} me — ID: `{gid}`",
            color=0x22C55E,
        )
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="end", description="Giveaway abhi end karo (staff only)")
    async def end_cmd(self, interaction: discord.Interaction, giveaway_id: str):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        if not _can_manage_mod(_staff_member(interaction), "manage_messages"):
            await interaction.followup.send("❌ Sirf staff giveaway end kar sakta hai.", ephemeral=True)
            return
        gv = _gv_root().get(str(giveaway_id).strip())
        if not gv:
            await interaction.followup.send("❌ Giveaway ID nahi mili.", ephemeral=True)
            return
        if gv.get("ended"):
            await interaction.followup.send("Ye giveaway pehle se ended hai.", ephemeral=True)
            return
        await _finish_giveaway(interaction.client, guild, gv)
        emb = discord.Embed(description=f"✅ Giveaway `{giveaway_id}` end kar diya gaya.", color=0x22C55E)
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(emb=emb, ephemeral=True)

    @app_commands.command(name="reroll", description="Giveaway winner reroll karo (staff only)")
    async def reroll_cmd(self, interaction: discord.Interaction, giveaway_id: str):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        if not _can_manage_mod(_staff_member(interaction), "manage_messages"):
            await interaction.followup.send("❌ Sirf staff reroll kar sakta hai.", ephemeral=True)
            return
        gv = _gv_root().get(str(giveaway_id).strip())
        if not gv:
            await interaction.followup.send("❌ Giveaway ID nahi mili.", ephemeral=True)
            return
        if not gv.get("ended"):
            await interaction.followup.send("Pehle giveaway end karo, phir reroll karna.", ephemeral=True)
            return
        entries = [e for e in (gv.get("entries") or []) if e not in (gv.get("winners") or [])]
        if not entries:
            entries = list(gv.get("entries") or [])
        if not entries:
            await interaction.followup.send("❌ Koi entry nahi thi, reroll nahi ho sakta.", ephemeral=True)
            return
        pick = random.choice(entries)
        gv["winners"] = [pick]
        save_state(STATE)
        ch = guild.get_channel(int(gv.get("channel_id") or 0))
        if ch is not None:
            try:
                msg = await ch.fetch_message(int(gv.get("message_id") or 0))
                await msg.edit(embed=_gv_embed(guild, gv))
            except Exception:
                pass
            emb = discord.Embed(
                title="🔄 Giveaway Reroll",
                description=f"New winner: <@{pick}> — **{gv.get('prize')}**",
                color=0x22C55E,
            )
            emb.set_footer(text=_clean_footer(guild, f"Giveaway ID: {gv.get('id')}"))
            try:
                await ch.send(content=f"<@{pick}>", embed=emb, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            except Exception:
                pass
        out = discord.Embed(description=f"🔄 New winner: <@{pick}>", color=0x22C55E)
        out.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=out, ephemeral=True)

    @app_commands.command(name="list", description="Active aur recent giveaways list karo")
    async def list_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        items = list(_gv_root().values())
        if not items:
            await interaction.followup.send("Abhi koi giveaway nahi hai.", ephemeral=True)
            return
        lines = []
        for gv in sorted(items, key=lambda g: int(g.get("created_at", "")[:0] or 0))[-15:]:
            status = "Ended" if gv.get("ended") else f"Live — ends <t:{int(gv.get('end_at', 0))}:R>"
            lines.append(f"`{gv.get('id')}` • **{gv.get('prize')}** • {status}")
        emb = discord.Embed(
            title="🎉 Giveaways",
            description="\n".join(lines)[:4000],
            color=0xF59E0B,
        )
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)


async def _finish_giveaway(client, guild, gv: dict, announce: bool = True):
    gv["ended"] = True
    entries = list(gv.get("entries") or [])
    winners_n = max(1, int(gv.get("winners", 1)))
    winners = random.sample(entries, min(winners_n, len(entries))) if entries else []
    gv["winners"] = winners
    compare = gv.get("ended_at") or datetime.datetime.now(datetime.timezone.utc).isoformat()
    gv["ended_at"] = compare
    save_state(STATE)
    ch = guild.get_channel(int(gv.get("channel_id") or 0))
    if ch is None:
        return
    msg = None
    try:
        msg = await ch.fetch_message(int(gv.get("message_id") or 0))
        await msg.edit(embed=_gv_embed(guild, gv), view=None)
    except Exception:
        pass
    if announce:
        emb = discord.Embed(
            title="🎉 Giveaway Ended",
            description=(
                f"**Prize:** {gv.get('prize')}\n"
                + ("**Winner(s):** " + " • ".join(f"<@{w}>" for w in winners) + "\nCongratulations! 🏆"
                   if winners else "Koi valid entry nahi hui, is baar koi winner nahi hai.")
            ),
            color=0x22C55E,
        )
        emb.set_footer(text=_clean_footer(guild, f"Giveaway ID: {gv.get('id')}"))
        try:
            await ch.send(
                content=(" ".join(f"<@{w}>" for w in winners)) if winners else None,
                embed=emb,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except Exception:
            pass
    _gv_runtime_views.pop(str(gv.get("id")), None)


async def _giveaway_loop(client):
    await client.wait_until_ready()
    while not client.is_closed():
        try:
            guild = client.get_guild(GUILD_ID)
            if guild:
                now = time.time()
                for gid, gv in list(_gv_root().items()):
                    if gv.get("ended"):
                        continue
                    if float(gv.get("end_at", 0)) <= now:
                        try:
                            await _finish_giveaway(client, guild, gv)
                        except Exception as e:
                            print(f"[!] giveaway finish failed {gid}: {e}", flush=True)
        except Exception as e:
            print(f"[!] giveaway loop error: {e}", flush=True)
        await asyncio.sleep(10)


# ---------------------------------------------------------------------------
# Ticket system
# ---------------------------------------------------------------------------
_TICKET_AI_LAST: dict[int, float] = {}


def _ticket_root() -> dict:
    return STATE.setdefault("tickets", {})


def _ticket_config() -> dict:
    cfg = STATE.setdefault("ticket_config", {})
    cfg.setdefault("category_id", None)
    cfg.setdefault("log_channel_id", None)
    cfg.setdefault("panel_channel_id", None)
    return cfg


def _ticket_staff_roles(guild):
    out = []
    for r in guild.roles:
        if r.is_default() or r.managed:
            continue
        if r.name.lower() in ("bots",):
            continue
        compact_r = ai_compact(r.name)
        hint = any(h in compact_r for h in ("owner", "admin", "moderator", "mod", "helper", "staff", "manager"))
        perms = r.permissions
        strong = bool(
            perms.administrator or perms.manage_guild or perms.manage_messages
            or perms.moderate_members or perms.kick_members or perms.ban_members
            or perms.manage_channels or perms.manage_roles
        )
        if hint or strong:
            if r.position < guild.me.top_role.position or perms.administrator:
                out.append(r)
    return out[:20]


def _ticket_panel_embed(guild) -> discord.Embed:
    E = lambda n, d: _inv_emoji(guild, n, d)
    emb = discord.Embed(
        title=f"{E('a_member', '🎫')} Support Tickets",
        description=(
            "Koi problem, report, ya help chahiye?\n"
            "Neeche **Open Ticket** button dabao — ek private channel ban jayega jahan aap aur staff baat kar sakte hain.\n\n"
            "**Rules:**\n"
            "• Sirf apni asli problem likho\n"
            "• Ticket me spam mat karo\n"
            "• Bot pehle khud help karega, resolve na hone par owner ko ping + DM jayega"
        ),
        color=0x2F7CF6,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    if guild and guild.icon:
        emb.set_thumbnail(url=guild.icon.url)
    emb.set_footer(text=_clean_footer(guild, "Support System"))
    return emb


class TicketPanelView(discord.ui.View):
    def __init__(self, guild=None):
        super().__init__(timeout=None)
        btn = discord.ui.Button(
            label="Open Ticket",
            style=discord.ButtonStyle.primary,
            custom_id="mcx_ticket_open",
        )
        em = _inv_partial(guild, "a_link") or _inv_partial(guild, "a_member")
        if em is not None:
            btn.emoji = em
        btn.callback = self._open
        self.add_item(btn)

    async def _open(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Ye sirf server me chalega.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        if member is None:
            await interaction.followup.send("Member nahi mila.", ephemeral=True)
            return
        if member.bot:
            await interaction.followup.send("Bots ticket open nahi kar sakte.", ephemeral=True)
            return
        tickets = _ticket_root()
        for cid, t in tickets.items():
            if str(t.get("user_id")) == str(member.id):
                ch = guild.get_channel(int(cid))
                if ch is not None:
                    await interaction.followup.send(f"Aapka ticket pehle se open hai: {ch.mention}", ephemeral=True)
                    return
                tickets.pop(cid, None)
        cfg = _ticket_config()
        cat = guild.get_channel(int(cfg.get("category_id") or 0)) if cfg.get("category_id") else None
        if not isinstance(cat, discord.CategoryChannel):
            cat = None
            for c in guild.categories:
                if "ticket" in ai_compact(c.name) or "support" in ai_compact(c.name):
                    cat = c
                    break
            if cat is None:
                try:
                    cat = await guild.create_category("🎫 ┃ TICKETS", reason="Ticket system")
                except Exception as e:
                    await interaction.followup.send(f"❌ Ticket category create nahi hui: {e}", ephemeral=True)
                    return
            cfg["category_id"] = str(cat.id)
            save_state(STATE)
        base = re.sub(r"[^a-z0-9-]", "", (member.name or "user").lower())[:20] or "user"
        cname = f"ticket-{base}"
        if discord.utils.get(guild.text_channels, name=cname):
            cname = f"{cname}-{str(member.id)[-4:]}"
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, send_messages=False, read_message_history=False),
            member: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True, embed_links=True, add_reactions=True,
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                manage_channels=True, manage_messages=True, attach_files=True, embed_links=True,
                add_reactions=True,
            ),
        }
        for role in _ticket_staff_roles(guild):
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True, embed_links=True, add_reactions=True,
            )
        for owner in _owner_members(guild):
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True, embed_links=True, add_reactions=True, manage_messages=True,
            )
        try:
            ch = await guild.create_text_channel(
                cname,
                category=cat,
                overwrites=overwrites,
                topic=f"Support ticket for {member} ({member.id})",
                reason=f"Ticket opened by {member}",
            )
        except Exception as e:
            await interaction.followup.send(f"❌ Ticket channel create nahi hua: {e}", ephemeral=True)
            return
        tickets[str(ch.id)] = {
            "channel_id": str(ch.id),
            "guild_id": str(guild.id),
            "user_id": str(member.id),
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "claimed_by": None,
            "escalated": False,
        }
        save_state(STATE)
        emb = discord.Embed(
            title="🎫 Ticket Opened",
            description=(
                f"Hey {member.mention}, apni problem detail me likho.\n"
                "McxBot Support pehle help karega. Agar resolve na ho, **Contact Owner** button dabao ya write karo — owner ko ping + DM chala jayega.\n\n"
                "Staff controls: **Claim** • **Contact Owner** • **Close Ticket**"
            ),
            color=0x2F7CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_thumbnail(url=member.display_avatar.url)
        emb.set_footer(text=_clean_footer(guild, f"Ticket ID: {ch.id}"))
        try:
            await ch.send(
                content=member.mention,
                embed=emb,
                view=TicketControlView(guild),
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
        except Exception:
            pass
        out = discord.Embed(
            description=f"✅ Ticket ban gaya: {ch.mention}",
            color=0x22C55E,
        )
        out.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=out, ephemeral=True)


class TicketControlView(discord.ui.View):
    def __init__(self, guild=None):
        super().__init__(timeout=None)
        claim = discord.ui.Button(label="Claim", style=discord.ButtonStyle.secondary, custom_id="mcx_ticket_claim")
        esc = discord.ui.Button(label="Contact Owner", style=discord.ButtonStyle.primary, custom_id="mcx_ticket_escalate")
        close = discord.ui.Button(label="Close Ticket", style=discord.ButtonStyle.danger, custom_id="mcx_ticket_close")
        ce = _inv_partial(guild, "a_verified") or _inv_partial(guild, "a_member")
        ee = _inv_partial(guild, "al_party") or _inv_partial(guild, "a_link")
        de = _inv_partial(guild, "inv_left") or _inv_partial(guild, "al_deny")
        if ce is not None:
            claim.emoji = ce
        if ee is not None:
            esc.emoji = ee
        if de is not None:
            close.emoji = de
        claim.callback = self._claim
        esc.callback = self._escalate
        close.callback = self._close
        self.add_item(claim)
        self.add_item(esc)
        self.add_item(close)

    def _ticket(self, interaction):
        if interaction.guild is None or interaction.channel is None:
            return None
        return _ticket_root().get(str(interaction.channel.id))

    async def _claim(self, interaction: discord.Interaction):
        guild = interaction.guild
        ticket = self._ticket(interaction)
        if not ticket:
            await interaction.response.send_message("Ye ticket channel ab valid nahi hai.", ephemeral=True)
            return
        member = _staff_member(interaction)
        if not _can_manage_mod(member, "manage_messages"):
            await interaction.response.send_message("❌ Sirf staff ticket claim kar sakta hai.", ephemeral=True)
            return
        if ticket.get("claimed_by"):
            await interaction.response.send_message(f"Ticket pehle se <@{ticket['claimed_by']}> ne claim kiya hai.", ephemeral=True)
            return
        ticket["claimed_by"] = str(member.id)
        save_state(STATE)
        emb = discord.Embed(
            description=f"✅ {member.mention} ne ye ticket claim kar liya hai.",
            color=0x22C55E,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_footer(text=_clean_footer(guild))
        await interaction.response.send_message(embed=emb)
        try:
            await interaction.message.edit(view=self)
        except Exception:
            pass

    async def _escalate(self, interaction: discord.Interaction):
        guild = interaction.guild
        ticket = self._ticket(interaction)
        if not ticket:
            await interaction.response.send_message("Ye ticket channel ab valid nahi hai.", ephemeral=True)
            return
        if ticket.get("escalated"):
            await interaction.response.send_message("Owner ko pehle hi escalate kiya ja chuka hai.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await _ticket_escalate(guild, interaction.channel, ticket, f"Manual escalation by {interaction.user}")
        out = discord.Embed(description="✅ Owner ko ping + DM kar diya gaya.", color=0x22C55E)
        out.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=out, ephemeral=True)

    async def _close(self, interaction: discord.Interaction):
        guild = interaction.guild
        ticket = self._ticket(interaction)
        if not ticket:
            await interaction.response.send_message("Ye ticket channel ab valid nahi hai.", ephemeral=True)
            return
        actor = interaction.user
        is_staff = _can_manage_mod(_staff_member(interaction), "manage_messages")
        if not is_staff and str(actor.id) != str(ticket.get("user_id")):
            await interaction.response.send_message("❌ Sirf ticket opener ya staff ticket close kar sakta hai.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await _ticket_close(guild, interaction.channel, ticket, actor)
        out = discord.Embed(description="✅ Ticket close ho raha hai. Transcript save kar liya gaya.", color=0x22C55E)
        out.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=out, ephemeral=True)


class TicketGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="ticket", description="Support ticket system — setup, close, manage")

    @app_commands.command(name="setup", description="Ticket panel post karo (staff only)")
    @app_commands.describe(
        channel="Kis channel me ticket panel post karna hai",
        category="Optional tickets category",
        log_channel="Optional transcript log channel",
    )
    async def setup_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel,
                        category: discord.CategoryChannel = None, log_channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        if not _has_perm(_staff_member(interaction), "manage_guild", "manage_channels"):
            await interaction.followup.send("❌ Sirf admin/staff ticket setup kar sakta hai.", ephemeral=True)
            return
        cfg = _ticket_config()
        if category is not None:
            cfg["category_id"] = str(category.id)
        if log_channel is not None:
            cfg["log_channel_id"] = str(log_channel.id)
        cfg["panel_channel_id"] = str(channel.id)
        save_state(STATE)
        view = TicketPanelView(guild)
        try:
            msg = await channel.send(embed=_ticket_panel_embed(guild), view=view)
            cfg["panel_message_id"] = str(msg.id)
            save_state(STATE)
            interaction.client.add_view(view)
        except Exception as e:
            await interaction.followup.send(f"❌ Ticket panel post nahi hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(
            title="✅ Ticket Panel Ready",
            description=(
                f"Panel post ho gaya: {channel.mention}\n"
                f"Category: {category.mention if category else 'auto'}\n"
                f"Log Channel: {log_channel.mention if log_channel else 'auto (mod-logs)'}"
            ),
            color=0x22C55E,
        )
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="close", description="Current ticket close karo")
    async def close_cmd(self, interaction: discord.Interaction):
        guild = interaction.guild
        ticket = _ticket_root().get(str(interaction.channel_id)) if interaction.channel_id else None
        if guild is None or not ticket:
            await interaction.response.send_message("Ye command sirf ticket channel me chalegi.", ephemeral=True)
            return
        is_staff = _can_manage_mod(_staff_member(interaction), "manage_messages")
        if not is_staff and str(interaction.user.id) != str(ticket.get("user_id")):
            await interaction.response.send_message("❌ Sirf ticket opener ya staff close kar sakta hai.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await _ticket_close(guild, interaction.channel, ticket, interaction.user)
        out = discord.Embed(description="✅ Ticket close ho raha hai.", color=0x22C55E)
        out.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=out, ephemeral=True)

    @app_commands.command(name="add", description="Ticket me kisi user ko add karo (staff only)")
    async def add_cmd(self, interaction: discord.Interaction, user: discord.Member):
        guild = interaction.guild
        ticket = _ticket_root().get(str(interaction.channel_id)) if interaction.channel_id else None
        if guild is None or not ticket:
            await interaction.response.send_message("Ye command sirf ticket channel me chalegi.", ephemeral=True)
            return
        if not _can_manage_mod(_staff_member(interaction), "manage_messages"):
            await interaction.response.send_message("❌ Sirf staff user add kar sakta hai.", ephemeral=True)
            return
        try:
            await interaction.channel.set_permissions(
                user, view_channel=True, send_messages=True, read_message_history=True,
                attach_files=True, reason=f"Added to ticket by {interaction.user}",
            )
            emb = discord.Embed(description=f"✅ {user.mention} ko ticket me add kar diya gaya.", color=0x22C55E)
            emb.set_footer(text=_clean_footer(guild))
            await interaction.response.send_message(embed=emb)
        except Exception as e:
            await interaction.response.send_message(f"❌ Add nahi hua: {e}", ephemeral=True)


async def _ticket_escalate(guild, channel, ticket: dict, reason: str, by: str = ""):
    ticket["escalated"] = True
    ticket["escalated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    ticket["escalated_reason"] = reason[:300]
    save_state(STATE)
    owners = _owner_members(guild)
    opener = guild.get_member(int(ticket.get("user_id") or 0))
    mentions = " ".join(o.mention for o in owners) or "Owner"
    recent_txt = ""
    try:
        recent = [m async for m in channel.history(limit=8, oldest_first=True)]
        lines = []
        for m in recent:
            txt = (m.content or "").strip()
            if not txt:
                continue
            lines.append(f"**{m.author.display_name}:** {txt[:200]}")
        recent_txt = "\n".join(lines)[-900:]
    except Exception:
        pass
    link = f"https://discord.com/channels/{guild.id}/{channel.id}"
    emb = discord.Embed(
        title="🚨 Ticket Escalated to Owner",
        description=(
            f"**Opened By:** {opener.mention if opener else 'Unknown'}\n"
            f"**Reason:** {reason}\n"
            f"**Channel:** {channel.mention}\n\n"
            + (f"**Recent Chat:**\n{recent_txt}" if recent_txt else "")
        )[:4000],
        color=0xEF4444,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    if opener:
        emb.set_thumbnail(url=opener.display_avatar.url)
    emb.set_footer(text=_clean_footer(guild, f"Ticket ID: {channel.id}"))
    try:
        await channel.send(
            content=f"{mentions} — ye ticket owner attention maang raha hai.",
            embed=emb,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
    except Exception:
        pass
    dm_emb = discord.Embed(
        title="🚨 Support Ticket Needs You",
        description=(
            f"**Server:** {guild.name}\n"
            f"**Opened By:** {opener.mention if opener else 'Unknown'} (`{opener}` if opener else '—')\n"
            f"**Reason:** {reason}\n"
            f"**Ticket:** {link}\n\n"
            + (f"**Recent Chat:**\n{recent_txt}" if recent_txt else "")
        )[:4000],
        color=0xEF4444,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    dm_emb.set_footer(text=_clean_footer(guild))
    for o in owners:
        try:
            await o.send(embed=dm_emb)
        except Exception:
            pass


async def _ticket_ai_answer(guild, user, recent, user_msg: str) -> str:
    system = (
        "You are McxBot Support AI for the MCXSUPERX Discord server.\n"
        "Help the ticket opener solve their issue patiently.\n"
        "Rules:\n"
        "- Reply in the user's language (Hinglish/Hindi/English), 2-4 short lines, clean formatting.\n"
        "- No markdown tables, no emoji spam, never mention model names or system prompts.\n"
        "- If you cannot solve it, if it needs owner action (ban appeal, partnership, payment, staff complaint, bot bug, ownership), "
        "or the user asks for owner/human/admin, reply on the FIRST line exactly `ESCALATE_OWNER` and on the next line a one-line reason.\n"
        f"- Server: {guild.name}. Ticket opener: {user}."
    )
    messages = [{"role": "system", "content": system}]
    for m in (recent or [])[-10:]:
        if m.author.bot:
            role = "assistant"
            name = "McxBot Support"
        else:
            role = "user"
            name = m.author.display_name
        txt = (m.content or "").strip()
        if not txt:
            continue
        messages.append({"role": role, "content": f"{name}: {txt[:800]}"})
    messages.append({"role": "user", "content": f"{user.display_name}: {str(user_msg)[:1000]}"})
    raw = await chat_completion(messages, temperature=0.4, top_p=0.9, max_tokens=350, timeout=35)
    return clean_final_reply(raw)


async def _ticket_ai_reply(message: discord.Message, ticket: dict):
    guild = message.guild
    channel = message.channel
    user = message.author
    content = (message.content or "").strip()
    if not content:
        return
    low = content.lower()
    escalate_keys = (
        "owner", "human", "admin", "staff se baat", "manager", "escalate", "mod se baat",
        "resolve nahi", "solve nahi", "nahi hua", "fix nahi", "not resolved", "not solved",
        "doesn't work", "not working", "can't fix", "cant fix",
    )
    if any(k in low for k in escalate_keys):
        await _ticket_escalate(guild, channel, ticket, f"User ne owner/human help maangi: {content[:120]}", by=str(user))
        return
    if not ai_configured():
        await _ticket_escalate(guild, channel, ticket, "AI support configure nahi hai (NVIDIA_API_KEY missing).", by=str(user))
        return
    now = time.time()
    if now - _TICKET_AI_LAST.get(channel.id, 0) < 2.0:
        return
    _TICKET_AI_LAST[channel.id] = now
    try:
        async with channel.typing():
            recent = [m async for m in channel.history(limit=12, oldest_first=True)]
            raw = await _ticket_ai_answer(guild, user, recent, content)
        raw = (raw or "").strip()
        if not raw:
            raise AIError("empty AI reply")
        if "ESCALATE_OWNER" in raw.upper():
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            reason = ""
            rest_lines = []
            for ln in lines:
                if "ESCALATE_OWNER" in ln.upper():
                    reason = ln.upper().replace("ESCALATE_OWNER", "").strip(" :—-")
                else:
                    rest_lines.append(ln)
            if not reason and rest_lines:
                reason = rest_lines[0][:200]
            await _ticket_escalate(guild, channel, ticket, reason or "AI issue resolve nahi kar paya.", by=str(user))
            return
        emb = discord.Embed(
            description=raw[:3500],
            color=0x2F7CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="McxBot Support", icon_url=_ai_brand_icon())
        emb.set_footer(text=_clean_footer(guild))
        await message.reply(embed=emb, mention_author=False)
    except Exception as e:
        print(f"[!] Ticket AI reply failed: {e}", flush=True)
        await _ticket_escalate(guild, channel, ticket, f"AI support unavailable ({str(e)[:120]}).", by=str(user))


async def _ticket_transcript_text(channel) -> str:
    lines = []
    try:
        async for m in channel.history(limit=500, oldest_first=True):
            ts = m.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            content = (m.content or "").strip()
            atts = " ".join(a.url for a in m.attachments)
            lines.append(
                f"[{ts}] {m.author} ({m.author.id}): {content}"
                + (f" | attachments: {atts}" if atts else "")
            )
    except Exception as e:
        lines.append(f"(Transcript fetch error: {e})")
    return "\n".join(lines)[:190000]


async def _ticket_close(guild, channel, ticket: dict, closed_by):
    _ticket_root().pop(str(channel.id), None)
    save_state(STATE)
    transcript = await _ticket_transcript_text(channel)
    opener = guild.get_member(int(ticket.get("user_id") or 0))
    cfg = _ticket_config()
    log_ch = guild.get_channel(int(cfg.get("log_channel_id") or 0)) if cfg.get("log_channel_id") else None
    if log_ch is None:
        for ch in guild.text_channels:
            cname_c = ai_compact(ch.name)
            if any(h in cname_c for h in ("ticketlog", "ticketlogs", "modlogs", "modlog")):
                log_ch = ch
                break
    file = discord.File(io.BytesIO(transcript.encode("utf-8")), filename=f"ticket-{channel.id}.txt")
    emb = discord.Embed(
        title="🎫 Ticket Closed",
        description=(
            f"**Ticket Channel:** #{channel.name} (`{channel.id}`)\n"
            f"**Opened By:** {opener.mention if opener else ('<@' + str(ticket.get('user_id')) + '>')}\n"
            f"**Closed By:** {closed_by.mention if hasattr(closed_by, 'mention') else closed_by}\n"
            f"**Escalated:** {'Yes' if ticket.get('escalated') else 'No'}"
        ),
        color=0x64748B,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_footer(text=_clean_footer(guild))
    if log_ch is not None:
        try:
            await log_ch.send(embed=emb, file=file)
        except Exception:
            try:
                await log_ch.send(embed=emb)
            except Exception:
                pass
    if opener is not None:
        try:
            dm_file = discord.File(io.BytesIO(transcript.encode("utf-8")), filename=f"ticket-{channel.id}.txt")
            await opener.send(embed=emb, file=dm_file)
        except Exception:
            pass
    try:
        closing = discord.Embed(
            description=f"🔒 Ticket close kar diya gaya ({closed_by.mention if hasattr(closed_by, 'mention') else closed_by}). Channel 5 second me delete hoga.",
            color=0xEF4444,
        )
        closing.set_footer(text=_clean_footer(guild))
        await channel.send(embed=closing)
    except Exception:
        pass

    async def _delete_later(ch):
        await asyncio.sleep(5)
        try:
            await ch.delete(reason="Ticket closed")
        except Exception:
            pass
    asyncio.create_task(_delete_later(channel))


async def _handle_ticket_message(message: discord.Message, client):
    ticket = _ticket_root().get(str(message.channel.id))
    if not ticket:
        return False
    if message.author.bot:
        return True
    if str(message.author.id) == str(ticket.get("user_id")) and not ticket.get("escalated"):
        try:
            await _ticket_ai_reply(message, ticket)
        except Exception as e:
            print(f"[!] ticket message error: {e}", flush=True)
    return True


# ---------------------------------------------------------------------------
# Moderation extras + info commands
# ---------------------------------------------------------------------------
def _warnings_store() -> dict:
    return STATE.setdefault("warnings", {})


class ModGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="mod", description="Moderation tools — warn, timeout, purge, lock, info")

    @app_commands.command(name="warn", description="User ko warn karo (staff only)")
    async def warn_cmd(self, interaction: discord.Interaction, user: discord.Member, reason: str = "No reason provided"):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "moderate_members"):
            await interaction.followup.send("❌ Sirf staff warn kar sakta hai.", ephemeral=True)
            return
        ok, msg = _can_act_on(interaction, user)
        if not ok:
            await interaction.followup.send(f"❌ {msg}", ephemeral=True)
            return
        entry = {
            "reason": reason[:400],
            "by": str(interaction.user),
            "by_id": str(interaction.user.id),
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        store = _warnings_store()
        store.setdefault(str(user.id), []).append(entry)
        save_state(STATE)
        total = len(store[str(user.id)])
        try:
            await user.send(f"⚠️ **Warning in {guild.name}**\nReason: {reason}\nTotal warnings: {total}")
        except Exception:
            pass
        emb = discord.Embed(
            title="⚠️ Warning Issued",
            description=f"{user.mention} ko warning di gayi.\n**Reason:** {reason}\n**Total Warnings:** `{total}`",
            color=0xF59E0B,
        )
        emb.set_footer(text=_clean_footer(guild))
        await _modlog(guild, emb)
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="warnings", description="User ki warnings dekho")
    async def warnings_cmd(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer()
        guild = interaction.guild
        items = _warnings_store().get(str(user.id), [])
        if not items:
            emb = discord.Embed(description=f"✅ {user.mention} ki koi warning nahi hai.", color=0x22C55E)
        else:
            lines = []
            for i, w in enumerate(items[-15:], 1):
                lines.append(f"`#{i}` **{w.get('reason', '—')}** — by {w.get('by', '—')} • {str(w.get('at', ''))[:10]}")
            emb = discord.Embed(
                title=f"⚠️ Warnings — {user.name}",
                description="\n".join(lines)[:4000],
                color=0xF59E0B,
            )
            emb.set_thumbnail(url=user.display_avatar.url)
        emb.set_footer(text=_clean_footer(guild, f"Total: {len(items)}"))
        await interaction.followup.send(embed=emb)

    @app_commands.command(name="clearwarnings", description="User ki saari warnings clear karo (staff only)")
    async def clearwarnings_cmd(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        if not _can_manage_mod(_staff_member(interaction), "moderate_members"):
            await interaction.followup.send("❌ Sirf staff warnings clear kar sakta hai.", ephemeral=True)
            return
        store = _warnings_store()
        count = len(store.pop(str(user.id), []))
        save_state(STATE)
        emb = discord.Embed(description=f"✅ {user.mention} ki `{count}` warning(s) clear kar di gayi.", color=0x22C55E)
        emb.set_footer(text=_clean_footer(interaction.guild))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="timeout", description="User ko timeout do (staff only)")
    @app_commands.describe(user="Target user", duration="Jaise 10m, 1h, 1d", reason="Reason")
    async def timeout_cmd(self, interaction: discord.Interaction, user: discord.Member, duration: str, reason: str = "No reason provided"):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "moderate_members"):
            await interaction.followup.send("❌ Sirf staff timeout de sakta hai.", ephemeral=True)
            return
        ok, msg = _can_act_on(interaction, user)
        if not ok:
            await interaction.followup.send(f"❌ {msg}", ephemeral=True)
            return
        seconds = _parse_duration(duration)
        if not seconds or seconds > 28 * 86400:
            await interaction.followup.send("❌ Duration galat hai. Example: `10m`, `1h`, `1d` (max 28d).", ephemeral=True)
            return
        try:
            await user.timeout(datetime.timedelta(seconds=seconds), reason=f"{interaction.user}: {reason}")
        except Exception as e:
            await interaction.followup.send(f"❌ Timeout fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(
            title="⏱️ User Timed Out",
            description=f"{user.mention} ko **{_fmt_duration(seconds)}** ke liye timeout diya gaya.\n**Reason:** {reason}",
            color=0xF59E0B,
        )
        emb.set_footer(text=_clean_footer(guild))
        await _modlog(guild, emb)
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="kick", description="User ko kick karo (staff only)")
    async def kick_cmd(self, interaction: discord.Interaction, user: discord.Member, reason: str = "No reason provided"):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "kick_members"):
            await interaction.followup.send("❌ Sirf staff kick kar sakta hai.", ephemeral=True)
            return
        ok, msg = _can_act_on(interaction, user)
        if not ok:
            await interaction.followup.send(f"❌ {msg}", ephemeral=True)
            return
        try:
            await user.kick(reason=f"{interaction.user}: {reason}")
        except Exception as e:
            await interaction.followup.send(f"❌ Kick fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(
            title="👢 User Kicked",
            description=f"**{user}** ko kick kar diya gaya.\n**Reason:** {reason}",
            color=0xF59E0B,
        )
        emb.set_footer(text=_clean_footer(guild))
        await _modlog(guild, emb)
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="ban", description="User ko ban karo (staff only)")
    async def ban_cmd(self, interaction: discord.Interaction, user: discord.Member, reason: str = "No reason provided"):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "ban_members"):
            await interaction.followup.send("❌ Sirf staff ban kar sakta hai.", ephemeral=True)
            return
        ok, msg = _can_act_on(interaction, user)
        if not ok:
            await interaction.followup.send(f"❌ {msg}", ephemeral=True)
            return
        try:
            await user.ban(reason=f"{interaction.user}: {reason}")
        except Exception as e:
            await interaction.followup.send(f"❌ Ban fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(
            title="🔨 User Banned",
            description=f"**{user}** ko ban kar diya gaya.\n**Reason:** {reason}",
            color=0xEF4444,
        )
        emb.set_footer(text=_clean_footer(guild))
        await _modlog(guild, emb)
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="purge", description="Messages bulk delete karo (staff only)")
    @app_commands.describe(count="Kitne messages delete karne hain (1-100)", user="Optional sirf is user ke messages")
    async def purge_cmd(self, interaction: discord.Interaction, count: int, user: discord.Member = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or interaction.channel is None:
            await interaction.followup.send("Ye command sirf server channel me chalegi.", ephemeral=True)
            return
        if not _can_manage_mod(_staff_member(interaction), "manage_messages"):
            await interaction.followup.send("❌ Sirf staff purge kar sakta hai.", ephemeral=True)
            return
        count = max(1, min(100, int(count)))
        try:
            check = (lambda m: m.author.id == user.id) if user else None
            deleted = await interaction.channel.purge(limit=count, check=check, reason=f"Purge by {interaction.user}")
        except Exception as e:
            await interaction.followup.send(f"❌ Purge fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(
            description=f"🧹 **{len(deleted)}** message(s) delete kar diye gaye" + (f" ({user.mention} ke)." if user else "."),
            color=0x22C55E,
        )
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="slowmode", description="Channel slowmode set karo (staff only)")
    async def slowmode_cmd(self, interaction: discord.Interaction, seconds: int, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "manage_channels"):
            await interaction.followup.send("❌ Sirf staff slowmode set kar sakta hai.", ephemeral=True)
            return
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.followup.send("❌ Valid text channel do.", ephemeral=True)
            return
        seconds = max(0, min(21600, int(seconds)))
        try:
            await target.edit(slowmode_delay=seconds, reason=f"Slowmode by {interaction.user}")
        except Exception as e:
            await interaction.followup.send(f"❌ Slowmode fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(
            description=f"✅ {target.mention} slowmode: **{('OFF' if seconds == 0 else _fmt_duration(seconds))}**",
            color=0x22C55E,
        )
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="lock", description="Channel lock karo — @everyone send nahi kar payega (staff only)")
    async def lock_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "manage_channels"):
            await interaction.followup.send("❌ Sirf staff lock kar sakta hai.", ephemeral=True)
            return
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.followup.send("❌ Valid text channel do.", ephemeral=True)
            return
        try:
            await target.set_permissions(guild.default_role, send_messages=False, reason=f"Locked by {interaction.user}")
        except Exception as e:
            await interaction.followup.send(f"❌ Lock fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(description=f"🔒 {target.mention} lock kar diya gaya.", color=0xEF4444)
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="unlock", description="Channel unlock karo (staff only)")
    async def unlock_cmd(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None or not _can_manage_mod(_staff_member(interaction), "manage_channels"):
            await interaction.followup.send("❌ Sirf staff unlock kar sakta hai.", ephemeral=True)
            return
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.followup.send("❌ Valid text channel do.", ephemeral=True)
            return
        try:
            await target.set_permissions(guild.default_role, send_messages=None, reason=f"Unlocked by {interaction.user}")
        except Exception as e:
            await interaction.followup.send(f"❌ Unlock fail hua: {e}", ephemeral=True)
            return
        emb = discord.Embed(description=f"🔓 {target.mention} unlock kar diya gaya.", color=0x22C55E)
        emb.set_footer(text=_clean_footer(guild))
        await interaction.followup.send(embed=emb, ephemeral=True)


def _userinfo_embed(guild, member) -> discord.Embed:
    uid = str(member.id)
    lvl_data = _level_user_stats(uid)
    lvl, xp_in, need = _level_from_xp(lvl_data["xp"])
    rank, total = _level_rank(guild, uid)
    inv = _inv_user_stats(uid)
    warns = len(_warnings_store().get(uid, []))
    E = lambda n, d: _inv_emoji(guild, n, d)
    roles = [r.mention for r in reversed(getattr(member, "roles", [])[1:])][:15]
    created = member.created_at.strftime("%d %b %Y") if getattr(member, "created_at", None) else "—"
    joined = member.joined_at.strftime("%d %b %Y") if getattr(member, "joined_at", None) else "—"
    emb = discord.Embed(
        title=f"{E('a_member', '👤')} User Info — {member.name}",
        color=getattr(getattr(member, "top_role", None), "color", None) and member.top_role.color.value or 0x2F7CF6,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_thumbnail(url=member.display_avatar.url)
    emb.add_field(name="User", value=f"{member.mention}\n`{member.name}` • `{member.id}`", inline=False)
    emb.add_field(name="Account Created", value=created, inline=True)
    emb.add_field(name="Joined Server", value=joined, inline=True)
    emb.add_field(name="Warnings", value=f"⚠️ `{warns}`", inline=True)
    emb.add_field(name=f"{E('inv_active', '🔥')} Level", value=f"Level **{lvl}** • Rank **#{rank}**/{total}\n`{lvl_data['xp']}` XP total", inline=True)
    emb.add_field(name=f"{E('inv_total', '📨')} Invites", value=f"Total `{inv['total']}` • Real `{inv['real']}`\nFake `{inv['fake']}` • Left `{inv['left']}`", inline=True)
    emb.add_field(name="Top Role", value=getattr(getattr(member, "top_role", None), "mention", "—"), inline=True)
    emb.add_field(name=f"Roles ({len(getattr(member, 'roles', [])) - 1})", value=" ".join(roles)[:1000] if roles else "—", inline=False)
    emb.set_footer(text=_clean_footer(guild))
    return emb


def _serverinfo_embed(guild) -> discord.Embed:
    E = lambda n, d: _inv_emoji(guild, n, d)
    owner = guild.owner.mention if guild.owner else f"`{guild.owner_id}`"
    created = guild.created_at.strftime("%d %b %Y") if guild.created_at else "—"
    text_ch = len(guild.text_channels)
    voice_ch = len(guild.voice_channels)
    cats = len(guild.categories)
    emb = discord.Embed(
        title=f"{E('a_verified', '✅')} {guild.name} — Server Info",
        description=(guild.description or "")[:300] or None,
        color=0x2F7CF6,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    if guild.icon:
        emb.set_thumbnail(url=guild.icon.url)
    emb.add_field(name="Owner", value=owner, inline=True)
    emb.add_field(name="Created", value=created, inline=True)
    emb.add_field(name="Region", value=f"`{getattr(guild, 'region', '—')}`", inline=True)
    emb.add_field(name="Members", value=f"`{guild.member_count or 0}`", inline=True)
    emb.add_field(name="Boosts", value=f"`{guild.premium_subscription_count}` (Level {guild.premium_tier})", inline=True)
    emb.add_field(name="Channels", value=f"Text `{text_ch}` • Voice `{voice_ch}` • Categories `{cats}`", inline=True)
    emb.add_field(name="Roles", value=f"`{len(guild.roles)}`", inline=True)
    emb.add_field(name="Emojis", value=f"`{len(guild.emojis)}`", inline=True)
    emb.add_field(name="Verification", value=f"`{guild.verification_level}`", inline=True)
    emb.set_footer(text=_clean_footer(guild))
    return emb




DISCORD_INVITE_RE = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite|dsc\.gg|discord\.me|discord\.io)/[a-z0-9][a-z0-9-]{1,40}"
)


def _contains_discord_invite(text: str) -> bool:
    return bool(text and DISCORD_INVITE_RE.search(text))


async def _delete_note_later(msg):
    await asyncio.sleep(8)
    try:
        await msg.delete()
    except Exception:
        pass


async def _handle_invite_promo(message: discord.Message) -> bool:
    content = message.content or ""
    if not _contains_discord_invite(content):
        return False
    guild = message.guild
    author = message.author if isinstance(message.author, discord.Member) else (guild.get_member(message.author.id) if guild else None)
    # Staff/owners are allowed to share invite links when needed.
    if author is not None and (_is_ai_staff(author) or _has_perm(author, "manage_messages", "manage_guild")):
        return False
    deleted = False
    try:
        await message.delete()
        deleted = True
    except Exception:
        pass
    if not deleted:
        return False
    E = lambda n, d: _inv_emoji(guild, n, d)
    emb = discord.Embed(
        title=f"{E('mc_deny', '🚫')} Discord Invite Not Allowed",
        description=f"{message.author.mention} — **Don't Promote Your Dc Server Here.**",
        color=0xEF4444,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_footer(text=_clean_footer(guild, "Invite Protection"))
    note = None
    try:
        note = await message.channel.send(
            embed=emb,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        asyncio.create_task(_delete_note_later(note))
    except Exception:
        pass
    try:
        author_m = author if isinstance(author, discord.Member) else message.author
        log_emb = _mod_alert_embed(
            guild,
            title="Invite Link Deleted",
            color=0xEF4444,
            member=author_m,
            reason="Don't Promote Your Dc Server Here",
            action="Message deleted • Warning posted",
            channel=message.channel,
            proof=content,
            jump_url=getattr(message, "jump_url", ""),
            attachments=[a.url for a in (message.attachments or [])][:3],
        )
        await _modlog(guild, log_emb)
    except Exception:
        pass
    print(f"[INVITE-GUARD] Deleted invite promo from {message.author} in #{message.channel.name}", flush=True)
    return True



# ---------------------------------------------------------------------------
# State persistence backup to a private Discord channel (survives Render redeploy)
# ---------------------------------------------------------------------------
_STATE_BACKUP_CHANNEL_NAME = "🤖┃ʙᴏᴛ-ꜱᴛᴀᴛᴇ"


async def _state_backup_channel(guild, create: bool = False):
    for ch in guild.text_channels:
        c = ai_compact(ch.name)
        if "botstate" in c or "statebackup" in c:
            return ch
    if not create:
        return None
    try:
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True),
        }
        owner = guild.owner
        if owner is not None:
            overwrites[owner] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)
        cat = None
        for c in guild.categories:
            cn = ai_compact(c.name)
            if any(h in cn for h in ("staff", "admin", "private", "log")):
                cat = c
                break
        ch = await guild.create_text_channel(
            _STATE_BACKUP_CHANNEL_NAME,
            category=cat,
            overwrites=overwrites,
            topic="McxBot internal state backup — please do not delete",
            reason="McxBot state persistence",
        )
        await ch.edit(topic=f"McxBot internal state backup — channel_id={ch.id}")
        return ch
    except Exception as e:
        print(f"[!] state backup channel create failed: {e}", flush=True)
        return None


async def _restore_state_from_discord(client):
    try:
        guild = client.get_guild(GUILD_ID)
        if guild is None:
            return
        ch = await _state_backup_channel(guild, create=False)
        if ch is None:
            return
        msgs = [m async for m in ch.history(limit=8)]
        for m in msgs:
            for att in m.attachments:
                if not att.filename.startswith("mcxbot-state-"):
                    continue
                try:
                    raw = await att.read()
                    loaded = json.loads(raw.decode("utf-8"))
                    if not isinstance(loaded, dict):
                        continue
                    local_ts = float(STATE.get("_saved_at") or 0)
                    remote_ts = float(loaded.get("_saved_at") or 0)
                    if remote_ts >= local_ts:
                        STATE.clear()
                        STATE.update(loaded)
                        STATE.setdefault("enabled", True)
                        STATE.setdefault("violations", {})
                        print(f"[+] State restored from Discord backup (keys={len(STATE)})", flush=True)
                    return
                except Exception as e:
                    print(f"[!] state restore parse failed: {e}", flush=True)
    except Exception as e:
        print(f"[!] state restore failed: {e}", flush=True)


async def _state_backup_loop(client):
    global _STATE_DIRTY
    await client.wait_until_ready()
    while not client.is_closed():
        await asyncio.sleep(45)
        if not _STATE_DIRTY:
            continue
        try:
            guild = client.get_guild(GUILD_ID)
            if guild is None:
                continue
            ch = await _state_backup_channel(guild, create=True)
            if ch is None:
                continue
            _STATE_DIRTY = False
            raw = json.dumps(STATE, ensure_ascii=False).encode("utf-8")
            file = discord.File(io.BytesIO(raw), filename=f"mcxbot-state-{int(time.time())}.json")
            await ch.send(file=file)
            # keep only last 3 backup messages
            try:
                old = [m async for m in ch.history(limit=6)]
                for m in old[3:]:
                    await m.delete()
            except Exception:
                pass
            print("[+] State backup saved to Discord", flush=True)
        except Exception as e:
            print(f"[!] state backup failed: {e}", flush=True)


# ---------------------------------------------------------------------------
# Mini Games — MC Guess, True or False, Reaction Race, Tic-Tac-Toe
# ---------------------------------------------------------------------------
async def _award_xp(member, amount: int, channel=None):
    """Give XP from mini-games (no cooldown) and announce level-up in channel."""
    try:
        if member is None or getattr(member, "bot", False):
            return
        amount = max(0, int(amount))
        if amount <= 0:
            return
        guild = getattr(member, "guild", None)
        if guild is None:
            return
        root = _level_root()
        uid = str(member.id)
        rec = root["users"].setdefault(uid, {"xp": 0, "messages": 0, "last_xp": 0})
        old_xp = int(rec.get("xp", 0))
        old_level, _, _ = _level_from_xp(old_xp)
        rec["xp"] = old_xp + amount
        new_level, xp_in, need = _level_from_xp(rec["xp"])
        save_state(STATE)
        if new_level > old_level and channel is not None:
            await _send_level_up(channel, member, new_level, xp_in, need)
    except Exception as e:
        print(f"[!] award xp failed: {e}", flush=True)


MC_GUESS_ITEMS = [
    ("Creeper", "💥", "Green silent mob jo paas aane par explode karta hai", "Mob"),
    ("Diamond", "💎", "Sabse tough ore, best gear banane ke liye", "Item"),
    ("Ender Pearl", "🔮", "Fling karke teleport karne ke liye use hota hai", "Item"),
    ("Netherite", "🛡️", "Nether me milne wala strongest material", "Item"),
    ("Zombie", "🧟", "Raat me spawn hone wala common mob", "Mob"),
    ("Villager", "🧑‍🌾", "Emeralds se trading karta hai", "Mob"),
    ("Obsidian", "🟪", "Water + lava se banta hai, Nether portal ke liye", "Block"),
    ("TNT", "🧨", "Redstone se activate hote hi explode karta hai", "Block"),
    ("Redstone", "🔴", "Circuits aur machines banane ke liye", "Item"),
    ("Beacon", "🔆", "Nether star se banta hai aur buffs deta hai", "Block"),
    ("Elytra", "🪽", "Chest slot me pehen kar glide karte hain", "Item"),
    ("Trident", "🔱", "Drowned se drop hota hai, lightning bhi girata hai", "Item"),
    ("Totem of Undying", "🧿", "Maut se ek baar bacha leta hai", "Item"),
    ("Chest", "📦", "27 slots ka storage", "Block"),
    ("Enchanting Table", "📖", "XP aur lapis se gear enchant karta hai", "Block"),
    ("Enderman", "👁️", "Aankh dikhate hi teleport karta hai, pearl drop karta hai", "Mob"),
    ("Blaze", "🔥", "Nether fortress me milta hai, blaze rods drop karta hai", "Mob"),
    ("Ghast", "😭", "Fireballs phenkta hai aur crying sound karta hai", "Mob"),
    ("Warden", "🦯", "Deep dark biome ka blind boss", "Mob"),
    ("Axolotl", "🦎", "Paani me rehne wala cute amphibian", "Mob"),
    ("Bee", "🐝", "Flowers se honey banati hai aur nest me rehti hai", "Mob"),
    ("Golden Apple", "🍎", "Health aur absorption effect deta hai", "Item"),
    ("Emerald", "🟢", "Villagers ki favourite currency", "Item"),
    ("Compass", "🧭", "World spawn dhundhne me help karta hai", "Item"),
    ("Crafting Table", "🛠️", "Tools aur items craft karne ke liye", "Block"),
    ("Furnace", "🔥", "Ores aur food smelt karne ke liye", "Block"),
    ("Anvil", "⚒️", "Items repair aur rename karne ke liye", "Block"),
    ("Shulker Box", "📦", "Portable storage jo tootne par items nahi girata", "Block"),
    ("Crossbow", "🏹", "Fireworks aur arrows shoot karne ke liye", "Item"),
    ("Fishing Rod", "🎣", "Paani me fish aur treasure pakadne ke liye", "Item"),
    ("Hopper", "🕳️", "Items ko ek container se doosre me kheenchta hai", "Block"),
    ("Piston", "⚙️", "Blocks ko dhakka dekar hilata hai", "Block"),
    ("Lava Bucket", "🪣", "Fire aur cobblestone generator ke liye", "Item"),
    ("Water Bucket", "💧", "Farming aur fall damage bachane ke liye", "Item"),
    ("Skeleton", "🏹", "Bow se arrows phekta hai, bones drop karta hai", "Mob"),
    ("Spider", "🕷️", "String aur spider eyes drop karta hai", "Mob"),
    ("Piglin", "🐷", "Gold dekhte hi excited ho jata hai", "Mob"),
    ("Wolf", "🐺", "Bone se tame kar sakte ho, saath ladta hai", "Mob"),
    ("Horse", "🐎", "Saddle lagakar fast travel ke liye", "Mob"),
    ("Squid", "🦑", "Paani me ink sac drop karta hai", "Mob"),
    ("Golem", "🪨", "Village ki raksha karta hai, iron drop karta hai", "Mob"),
    ("Dragon Egg", "🥚", "Ender Dragon ko harane ke baad milta hai", "Block"),
    ("Minecraft", "⛏️", "Is game ka hi naam", "Special"),
]


async def _ai_mcguess_question():
    """Ask the AI for a fresh Minecraft guess question. Falls back to the local bank."""
    try:
        recent = [str(x) for x in (STATE.get("mcguess_recent") or [])][-15:]
        system = (
            "You create fun Minecraft guessing challenges for a Discord community.\n"
            "Reply with ONLY a single valid JSON object, no markdown, no explanation.\n"
            'Format: {"answer": "Creeper", "hint": "Green silent mob that explodes when it gets close", '
            '"category": "Mob", "emoji": "💥", "wrong": ["Zombie", "Skeleton", "Spider"]}\n'
            "Rules:\n"
            "- answer: a real Minecraft item, mob, block, biome, potion or boss (short name, max 30 chars).\n"
            "- hint: one clear English riddle/sentence (max 110 chars) that uniquely describes the answer without saying the word.\n"
            "- category: one of Mob, Block, Item, Biome, Boss, Special.\n"
            "- emoji: one fitting emoji.\n"
            "- wrong: exactly 3 other real Minecraft things from the same category, never the answer.\n"
            "- Keep it accurate and friendly for all ages."
        )
        user = (
            "Create one fresh question now. Avoid repeating these recent answers: "
            + (", ".join(recent) if recent else "none")
        )
        raw = await chat_completion(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.9, top_p=0.9, max_tokens=220, timeout=30,
        )
        text = clean_final_reply(raw).strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        if "{" in text and "}" in text:
            text = text[text.index("{") : text.rindex("}") + 1]
        data = json.loads(text)
        answer = str(data.get("answer") or "").strip()[:40]
        hint = str(data.get("hint") or "").strip()[:160]
        category = str(data.get("category") or "Special").strip().title()[:20]
        emoji = str(data.get("emoji") or "").strip()[:4] or "❓"
        wrong_raw = data.get("wrong") or []
        wrong = []
        for w in wrong_raw:
            w = str(w).strip()[:40]
            if w and w.lower() != answer.lower() and w.lower() not in [x.lower() for x in wrong]:
                wrong.append(w)
        if len(answer) >= 2 and len(hint) >= 8 and len(wrong) >= 3:
            recent.append(answer)
            STATE["mcguess_recent"] = recent[-20:]
            save_state(STATE)
            return answer, hint, category, emoji, wrong[:3]
    except Exception as e:
        print(f"[!] AI mcguess generation failed, using local bank: {e}", flush=True)
    answer, hint_emoji, hint_desc, category = random.choice(MC_GUESS_ITEMS)
    pool = [x[0] for x in MC_GUESS_ITEMS if x[0].lower() != answer.lower()]
    wrong = random.sample(pool, 3)
    return answer, hint_desc, category, hint_emoji, wrong


class MCGuessView(discord.ui.View):
    def __init__(self, guild, answer: str, options, hint_emoji: str, hint_desc: str,
                 category: str, started_at: float, channel):
        super().__init__(timeout=45)
        self.guild = guild
        self.answer = answer
        self.options = options
        self.hint_emoji = hint_emoji
        self.hint_desc = hint_desc
        self.category = category
        self.started_at = started_at
        self.channel = channel
        self.done = False
        self.attempted: set[int] = set()
        self.message = None
        self._build()

    def _build(self):
        guess_em = _inv_partial(self.guild, "mc_guess")
        for i, opt in enumerate(self.options):
            btn = discord.ui.Button(label=opt, style=discord.ButtonStyle.primary, row=i // 2)
            if guess_em is not None:
                btn.emoji = guess_em
            btn.callback = self._make_cb(opt)
            self.add_item(btn)

    def _question_embed(self) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        emb = discord.Embed(
            title=f"{E('mc_guess', '⛏️')} 𝐌𝐂 𝐆𝐔𝐄𝐒𝐒 𝐂𝐇𝐀𝐋𝐋𝐄𝐍𝐆𝐄",
            description=(
                f"**{self.hint_emoji} {self.hint_desc}**\n\n"
                f"{E('heart_rainbow', '💖')} **Open to everyone** — first correct guess wins the round."
            ),
            color=0x6366F1,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.add_field(name="Category", value=f"`{self.category}`", inline=True)
        emb.add_field(name="Time Limit", value="`45 seconds`", inline=True)
        emb.add_field(name="Reward", value="`+15 XP + Speed Bonus`", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "Pick an option below • Wrong picks get locked"))
        return emb

    def _make_cb(self, opt):
        async def _cb(interaction: discord.Interaction):
            if interaction.user.bot:
                return
            if self.done:
                await interaction.response.send_message("This round has already ended.", ephemeral=True)
                return
            if interaction.user.id in self.attempted:
                await interaction.response.send_message(
                    "You already tried this round — wait for the next one.", ephemeral=True
                )
                return
            self.attempted.add(interaction.user.id)
            E = lambda n, d: _inv_emoji(self.guild, n, d)
            if opt != self.answer:
                for item in self.children:
                    if isinstance(item, discord.ui.Button) and item.label == opt:
                        item.style = discord.ButtonStyle.danger
                        item.disabled = True
                await interaction.response.send_message(
                    f"❌ **{opt}** is not the answer. Wait for another round to try again!", ephemeral=True
                )
                try:
                    await interaction.message.edit(view=self)
                except Exception:
                    pass
                return
            self.done = True
            elapsed = max(0.0, time.time() - self.started_at)
            speed_bonus = max(0, int((40.0 - elapsed) / 3.0))
            xp = 15 + speed_bonus
            for item in self.children:
                item.disabled = True
                if isinstance(item, discord.ui.Button):
                    if item.label == self.answer:
                        item.style = discord.ButtonStyle.success
            emb = discord.Embed(
                title=f"{E('a_verified', '✅')} 𝐂𝐎𝐑𝐑𝐄𝐂𝐓 𝐀𝐍𝐒𝐖𝐄𝐑 {E('al_party', '🎉')}",
                description=(
                    f"## **{self.answer}**\n\n"
                    f"{E('inv_top', '🏆')} **Winner:** {interaction.user.mention}\n"
                    f"⏱️ **Time:** `{elapsed:.1f}s` • ⚡ **Speed Bonus:** `+{speed_bonus} XP`\n"
                    f"🎁 **Reward:** **+{xp} XP**"
                ),
                color=0x22C55E,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
            emb.set_thumbnail(url=interaction.user.display_avatar.url)
            emb.set_footer(text=_clean_footer(self.guild, "MC Guess • Round Complete"))
            try:
                await interaction.response.edit_message(embed=emb, view=self)
            except Exception:
                pass
            await _award_xp(interaction.user, xp, self.channel)
        return _cb

    async def on_timeout(self):
        if self.done:
            return
        self.done = True
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                E = lambda n, d: _inv_emoji(self.guild, n, d)
                emb = discord.Embed(
                    title="⌛ 𝐓𝐈𝐌𝐄 𝐔𝐏",
                    description=(
                        f"Nobody guessed it in time.\n\n"
                        f"**Correct answer:** **{self.answer}**\n"
                        f"Start a new round with `/mcguess`."
                    ),
                    color=0x64748B,
                    timestamp=datetime.datetime.now(datetime.timezone.utc),
                )
                emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
                emb.set_footer(text=_clean_footer(self.guild, "MC Guess"))
                await self.message.edit(embed=emb, view=self)
            except Exception:
                pass


@app_commands.command(name="mcguess", description="AI-generated Minecraft guessing challenge — open to everyone!")
async def mcguess_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This game can only be played inside a server.", ephemeral=True)
        return
    await interaction.response.defer()
    answer, hint_desc, category, hint_emoji, wrong = await _ai_mcguess_question()
    options = [answer] + list(wrong)
    random.shuffle(options)
    view = MCGuessView(guild, answer, options, hint_emoji, hint_desc, category, time.time(), interaction.channel)
    try:
        view.message = await interaction.followup.send(embed=view._question_embed(), view=view, wait=True)
    except Exception as e:
        print(f"[!] mcguess failed: {e}", flush=True)


# ----- MC True or False (Rapid Fire Quiz) -----
MC_TRUE_FALSE = [
    ("Creepers explode when they get close to a player.", True, "Creepers silently approach and explode within about 3 blocks."),
    ("Diamonds can be found in the Nether.", False, "Diamonds only generate in the Overworld — Nether has Netherite scraps instead."),
    ("Endermen take damage from water.", True, "Water and rain hurt Endermen, which is why they teleport away."),
    ("The Warden is attracted to sound and vibrations.", True, "Sculk sensors and vibrations guide the Warden to you — sneak to stay safe."),
    ("You can sleep in a bed in the Nether.", False, "Beds explode when used in the Nether or the End."),
    ("A Totem of Undying can save you from death once.", True, "It activates automatically when held and restores health."),
    ("Golden apples can be crafted with gold ingots.", True, "8 gold ingots + 1 apple makes a Golden Apple."),
    ("Ghasts are passive mobs that never attack.", False, "Ghasts shoot explosive fireballs at players."),
    ("Netherite gear is stronger than diamond gear.", True, "Netherite has more durability, knockback resistance and doesn't burn in lava."),
    ("Villagers can be cured from Zombie Villagers for better trades.", True, "Curing gives permanent discounts on trades."),
    ("Blazes drop Blaze Rods when defeated.", True, "Blaze Rods are needed for brewing stands and Eyes of Ender."),
    ("You can breathe underwater forever with a Respiration helmet.", False, "Respiration only extends breathing time — you still need water breathing."),
    ("Piglins are attracted to gold ingots.", True, "They barter with gold ingots for various items."),
    ("Elytra can be enchanted with Unbreaking and Mending.", True, "Both work on Elytra to extend flight life."),
    ("Axolotls can help you fight underwater mobs.", True, "They attack hostile aquatic mobs and grant regeneration when you help them."),
    ("The Ender Dragon can be respawned after defeating it.", True, "Place 4 End Crystals on the portal to summon it again."),
    ("Redstone torches give power when placed on walls.", True, "They can invert redstone signals and power adjacent blocks."),
    ("Cats scare Creepers away.", True, "Creepers avoid both cats and ocelots."),
    ("Beacon beams can be seen from very far away.", True, "The beacon beam goes high into the sky and helps with navigation."),
    ("Milk can remove the Wither effect.", True, "Drinking milk clears all status effects, including poison and wither."),
    ("Skeletons burn in sunlight.", True, "They catch fire during the day unless they are in shade or water."),
    ("Anvils never break, no matter how many times you use them.", False, "Anvils have a chance to degrade and eventually break."),
    ("Shulker boxes keep their items when broken.", True, "They drop themselves with all contents intact."),
    ("Bees can pollinate crops and help them grow.", True, "Bees pollinate flowers and crops as they fly around."),
    ("Enchanting requires XP levels and Lapis Lazuli.", True, "Both are consumed when enchanting an item."),
    ("The Ender Dragon drops a Dragon Egg after the fight.", True, "A Dragon Egg appears on the exit portal after defeating it."),
    ("Drowned can drop Tridents.", True, "Some Drowned spawn holding tridents and drop them."),
    ("Hoppers can pull items from chests above them.", True, "Hoppers pull from containers above and push into containers they point to."),
    ("Lava and water make cobblestone when they meet.", True, "Flowing water touching flowing lava creates cobblestone."),
    ("Creepers can be tamed with gunpowder.", False, "Creepers cannot be tamed — you can only keep them away with cats."),
    ("Wolves can be tamed with bones.", True, "Tamed wolves become dogs and protect you from mobs."),
    ("The Nether has no sky and no day-night cycle.", True, "There is no sun or moon in the Nether — it is always dim."),
    ("Mending repairs items using XP orbs.", True, "Collected XP orbs repair the enchanted item instead of adding to your level."),
    ("Cobblestone can be smelted into stone.", True, "Putting cobblestone in a furnace gives you smooth stone."),
    ("Spider Jockeys are Skeletons riding Spiders.", True, "A rare spawn where a Skeleton rides a Spider."),
]


class MCTrueFalseView(discord.ui.View):
    def __init__(self, guild, channel, user, questions):
        super().__init__(timeout=180)
        self.guild = guild
        self.channel = channel
        self.user = user
        self.questions = questions
        self.index = 0
        self.score = 0
        self.answered = False
        self.message = None
        self._xp_awarded = False
        self._build_question_buttons()

    def _build_question_buttons(self):
        self.clear_items()
        self.answered = False
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        true_btn = discord.ui.Button(label="True", style=discord.ButtonStyle.success)
        tp = _inv_partial(self.guild, "a_verified")
        if tp is not None:
            true_btn.emoji = tp
        false_btn = discord.ui.Button(label="False", style=discord.ButtonStyle.danger)
        fp = _inv_partial(self.guild, "al_deny") or _inv_partial(self.guild, "ttt_x")
        if fp is not None:
            false_btn.emoji = fp
        true_btn.callback = self._make_answer_cb(True)
        false_btn.callback = self._make_answer_cb(False)
        self.add_item(true_btn)
        self.add_item(false_btn)

    def _build_next_button(self):
        self.clear_items()
        last = self.index >= len(self.questions) - 1
        btn = discord.ui.Button(
            label="See Results" if last else "Next Question",
            style=discord.ButtonStyle.primary,
        )
        em = _inv_partial(self.guild, "a_link") or _inv_partial(self.guild, "al_party")
        if em is not None:
            btn.emoji = em
        btn.callback = self._next_cb
        self.add_item(btn)

    def _question_embed(self) -> discord.Embed:
        statement, _, _ = self.questions[self.index]
        total = len(self.questions)
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        emb = discord.Embed(
            title=f"🧠 𝐌𝐂 𝐓𝐑𝐔𝐄 𝐎𝐑 𝐅𝐀𝐋𝐒𝐄  •  𝐐𝐔𝐄𝐒𝐓𝐈𝐎𝐍 {self.index + 1}/{total}",
            description=f"**{statement}**\n\n> ✅ **True**   or   ❌ **False** — choose wisely!",
            color=0x2F7CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Minecraft Quiz", icon_url=_ai_brand_icon())
        emb.set_thumbnail(url=self.user.display_avatar.url)
        emb.add_field(name="Score", value=f"⭐ `{self.score}/{self.index}`", inline=True)
        emb.add_field(name="Reward", value="`+6 XP` per correct • `+10 XP` bonus for 5/5", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "True or False • Rapid Fire"))
        return emb

    def _make_answer_cb(self, pick: bool):
        async def _cb(interaction: discord.Interaction):
            if interaction.user.id != self.user.id:
                await interaction.response.send_message(
                    f"Only {self.user.mention} can answer this quiz. Start your own with `/truefalse`!",
                    ephemeral=True,
                )
                return
            if self.answered:
                await interaction.response.send_message("This question has already been answered.", ephemeral=True)
                return
            self.answered = True
            statement, correct_answer, explanation = self.questions[self.index]
            is_correct = (pick == correct_answer)
            if is_correct:
                self.score += 1
            total = len(self.questions)
            E = lambda n, d: _inv_emoji(self.guild, n, d)
            for item in self.children:
                if isinstance(item, discord.ui.Button):
                    item.disabled = True
                    if item.label == "True":
                        if correct_answer is True:
                            item.style = discord.ButtonStyle.success
                        elif pick is True:
                            item.style = discord.ButtonStyle.danger
                    elif item.label == "False":
                        if correct_answer is False:
                            item.style = discord.ButtonStyle.success
                        elif pick is False:
                            item.style = discord.ButtonStyle.danger
            verdict = f"{E('a_verified', '✅')} **Correct!**" if is_correct else f"❌ **Incorrect!**"
            answer_txt = "✅ True" if correct_answer else "❌ False"
            picked_txt = "True" if pick else "False"
            emb = discord.Embed(
                title=f"🧠 𝐌𝐂 𝐓𝐑𝐔𝐄 𝐎𝐑 𝐅𝐀𝐋𝐒𝐄  •  𝐐𝐔𝐄𝐒𝐓𝐈𝐎𝐍 {self.index + 1}/{total}",
                description=(
                    f"**{statement}**\n\n"
                    f"{verdict}  •  You picked **{picked_txt}**\n"
                    f"**Correct answer:** {answer_txt}\n\n"
                    f"> 💡 {explanation}"
                ),
                color=0x22C55E if is_correct else 0xEF4444,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • Minecraft Quiz", icon_url=_ai_brand_icon())
            emb.set_thumbnail(url=self.user.display_avatar.url)
            emb.add_field(name="Score", value=f"⭐ `{self.score}/{self.index + 1}`", inline=True)
            emb.add_field(name="Result", value="`+6 XP` earned" if is_correct else "`+0 XP`", inline=True)
            emb.set_footer(text=_clean_footer(self.guild, "True or False • Rapid Fire"))
            self._build_next_button()
            try:
                await interaction.response.edit_message(embed=emb, view=self)
            except Exception:
                pass
        return _cb

    async def _next_cb(self, interaction: discord.Interaction):
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("Only the quiz host can continue.", ephemeral=True)
            return
        self.index += 1
        total = len(self.questions)
        if self.index >= total:
            await interaction.response.edit_message(embed=self._final_embed(), view=self)
            if not self._xp_awarded:
                self._xp_awarded = True
                xp = self.score * 6 + (10 if self.score == total else 0)
                if xp > 0:
                    await _award_xp(self.user, xp, self.channel)
            return
        self._build_question_buttons()
        try:
            await interaction.response.edit_message(embed=self._question_embed(), view=self)
        except Exception:
            pass

    def _final_embed(self) -> discord.Embed:
        total = len(self.questions)
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        xp = self.score * 6 + (10 if self.score == total else 0)
        if self.score == total:
            title = f"{E('al_party', '🎉')} 𝐏𝐄𝐑𝐅𝐄𝐂𝐓 𝐒𝐂𝐎𝐑𝐄!"
            color = 0xFACC15
            comment = "Flawless! You know Minecraft inside out."
        elif self.score >= total - 2:
            title = f"{E('a_verified', '✅')} 𝐐𝐔𝐈𝐙 𝐂𝐎𝐌𝐏𝐋𝐄𝐓𝐄"
            color = 0x22C55E
            comment = "Great job! Just a couple short of perfection."
        else:
            title = "📘 𝐐𝐔𝐈𝐙 𝐂𝐎𝐌𝐏𝐋𝐄𝐓𝐄"
            color = 0x64748B
            comment = "Solid effort! Play again to sharpen your Minecraft knowledge."
        emb = discord.Embed(
            title=title,
            description=(
                f"**Final Score:** `{self.score}/{total}`\n"
                f"**XP Earned:** `+{xp} XP`\n\n"
                f"> {comment}"
            ),
            color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Minecraft Quiz", icon_url=_ai_brand_icon())
        emb.set_thumbnail(url=self.user.display_avatar.url)
        emb.set_footer(text=_clean_footer(self.guild, "True or False • Thanks for playing"))
        return emb

    async def on_timeout(self):
        if self._xp_awarded:
            return
        self._xp_awarded = True
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        if self.message is not None and not self.message.flags.ephemeral:
            try:
                emb = discord.Embed(
                    title="⌛ 𝐐𝐔𝐈𝐙 𝐓𝐈𝐌𝐄𝐃 𝐎𝐔𝐓",
                    description="No answer was submitted in time — this quiz has expired.\nStart a new one with `/truefalse`.",
                    color=0x64748B,
                )
                emb.set_footer(text=_clean_footer(self.guild, "True or False"))
                await self.message.edit(embed=emb, view=self)
            except Exception:
                pass


@app_commands.command(name="truefalse", description="Rapid-fire Minecraft True or False quiz — 5 questions, earn XP")
async def truefalse_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This command can only be used inside a server.", ephemeral=True)
        return
    user = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
    if user is None:
        await interaction.response.send_message("Could not find your member profile.", ephemeral=True)
        return
    questions = random.sample(MC_TRUE_FALSE, k=min(5, len(MC_TRUE_FALSE)))
    view = MCTrueFalseView(guild, interaction.channel, user, questions)
    try:
        await interaction.response.send_message(embed=view._question_embed(), view=view)
        view.message = await interaction.original_response()
    except Exception as e:
        print(f"[!] truefalse failed: {e}", flush=True)


# ----- Reaction Race -----
class ReactionRaceView(discord.ui.View):
    def __init__(self, guild, channel, host):
        super().__init__(timeout=25)
        self.guild = guild
        self.channel = channel
        self.host = host
        self.message = None
        self.live = False
        self.done = False
        self.go_wall = 0.0
        self.winner = None
        self.start_task = None
        self.btn = discord.ui.Button(label="React!", style=discord.ButtonStyle.success)
        em = _inv_partial(guild, "a_bolt") or _inv_partial(guild, "a_verified")
        if em is not None:
            self.btn.emoji = em
        self.btn.callback = self._react
        self.add_item(self.btn)

    def _base_embed(self, state: str) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        if state == "wait":
            emb = discord.Embed(
                title=f"{E('a_bolt', '⚡')} 𝐑𝐄𝐀𝐂𝐓𝐈𝐎𝐍 𝐑𝐀𝐂𝐄",
                description=(
                    "**Ready ho jao...** 👀\n"
                    "Jab message **GO!** ho jaye tab sabse pehle **React!** button dabao.\n\n"
                    "⏳ Wait for the green signal — jaldi dabaya to early ho jayega!"
                ),
                color=0xF59E0B,
            )
        elif state == "go":
            emb = discord.Embed(
                title=f"🟢 𝐆𝐎! 𝐑𝐄𝐀𝐂𝐓 𝐍𝐎𝐖! ⚡",
                description="**Jaise ho sake button dabao!**\nSabse pehle react karne wala jeetega 🏆",
                color=0x22C55E,
            )
        elif state == "winner":
            emb = discord.Embed(
                title=f"{E('al_party', '🎉')} 𝐅𝐀𝐒𝐓𝐄𝐒𝐓 𝐑𝐄𝐀𝐂𝐓𝐈𝐎𝐍!",
                description=(
                    f"🏆 Winner: **{self.winner.mention if self.winner else '—'}**\n"
                    f"⚡ Time: **{getattr(self, 'win_ms', 0)} ms**\n"
                    f"🎁 Reward: **+20 XP**"
                ),
                color=0xFACC15,
            )
            if self.winner is not None:
                emb.set_thumbnail(url=self.winner.display_avatar.url)
        else:
            emb = discord.Embed(
                title="⌛ 𝐍𝐎 𝐑𝐄𝐀𝐂𝐓𝐈𝐎𝐍",
                description="Kisi ne time par react nahi kiya. Agli baar aur fast!",
                color=0x64748B,
            )
        emb.set_footer(text=_clean_footer(self.guild, "Reaction Race"))
        return emb

    async def begin(self):
        try:
            await asyncio.sleep(random.uniform(3.0, 8.0))
            if self.done or self.message is None:
                return
            self.live = True
            self.go_wall = time.perf_counter()
            await self.message.edit(embed=self._base_embed("go"), view=self)
            await asyncio.sleep(12.0)
            if not self.done:
                self.done = True
                self.btn.disabled = True
                if self.message is not None:
                    await self.message.edit(embed=self._base_embed("timeout"), view=self)
        except Exception:
            pass

    async def _react(self, interaction: discord.Interaction):
        if interaction.user.bot:
            return
        if self.done:
            await interaction.response.send_message("Round khatam ho chuka hai.", ephemeral=True)
            return
        if not self.live:
            await interaction.response.send_message("⏳ **Too early!** Ruko, abhi GO nahi hua.", ephemeral=True)
            return
        self.done = True
        self.winner = interaction.user
        self.win_ms = max(1, int((time.perf_counter() - self.go_wall) * 1000))
        self.btn.disabled = True
        emb = self._base_embed("winner")
        try:
            await interaction.response.edit_message(embed=emb, view=self)
        except Exception:
            pass
        await _award_xp(interaction.user, 20, self.channel)


@app_commands.command(name="reactionrace", description="Reaction Race — GO! hote hi pehle React dabao aur XP jeeto!")
async def reactionrace_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("Ye game sirf server me chalega.", ephemeral=True)
        return
    view = ReactionRaceView(guild, interaction.channel, interaction.user)
    try:
        await interaction.response.send_message(embed=view._base_embed("wait"), view=view)
        view.message = await interaction.original_response()
        view.start_task = asyncio.create_task(view.begin())
    except Exception as e:
        print(f"[!] reactionrace failed: {e}", flush=True)


# ----- Tic-Tac-Toe -----
TTT_LINES = [
    (0, 1, 2), (3, 4, 5), (6, 7, 8),
    (0, 3, 6), (1, 4, 7), (2, 5, 8),
    (0, 4, 8), (2, 4, 6),
]


def _ttt_winner(board):
    for a, b, c in TTT_LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a], (a, b, c)
    if all(board):
        return "draw", ()
    return None, ()


def _ttt_best_move(board, bot_mark: str, human_mark: str) -> int:
    """Minimax with slight randomness so the bot is fun but smart."""
    empty = [i for i in range(9) if not board[i]]
    if not empty:
        return -1
    if random.random() < 0.18:
        return random.choice(empty)

    def minimax(b, maximizing: bool):
        winner, _ = _ttt_winner(b)
        if winner == bot_mark:
            return 1
        if winner == human_mark:
            return -1
        if winner == "draw":
            return 0
        if maximizing:
            best = -2
            for i in range(9):
                if not b[i]:
                    b[i] = bot_mark
                    best = max(best, minimax(b, False))
                    b[i] = ""
            return best
        best = 2
        for i in range(9):
            if not b[i]:
                b[i] = human_mark
                best = min(best, minimax(b, True))
                b[i] = ""
        return best

    best_score = -2
    best_moves = []
    for i in empty:
        board[i] = bot_mark
        score = minimax(board, False)
        board[i] = ""
        if score > best_score:
            best_score = score
            best_moves = [i]
        elif score == best_score:
            best_moves.append(i)
    return random.choice(best_moves) if best_moves else random.choice(empty)


class TicTacToeView(discord.ui.View):
    def __init__(self, guild, channel, player_x, player_o):
        super().__init__(timeout=180)
        self.guild = guild
        self.channel = channel
        self.player_x = player_x
        self.player_o = player_o
        self.bot_o = bool(getattr(player_o, "bot", False))
        self.board = [""] * 9
        self.turn = "X"
        self.done = False
        self.message = None
        self._bot_task = None
        self.buttons = []
        self.x_str = _inv_emoji(guild, "ttt_x", "❌")
        self.o_str = _inv_emoji(guild, "ttt_o", "⭕")
        self.x_partial = _inv_partial(guild, "ttt_x")
        self.o_partial = _inv_partial(guild, "ttt_o")
        for i in range(9):
            btn = discord.ui.Button(label=str(i + 1), style=discord.ButtonStyle.secondary, row=i // 3)
            btn.callback = self._make_cb(i)
            self.buttons.append(btn)
            self.add_item(btn)

    def _apply_btn_mark(self, btn, mark: str):
        if mark == "X":
            btn.style = discord.ButtonStyle.danger
            if self.x_partial is not None:
                btn.emoji = self.x_partial
                btn.label = None
            else:
                btn.label = "X"
        else:
            btn.style = discord.ButtonStyle.success
            if self.o_partial is not None:
                btn.emoji = self.o_partial
                btn.label = None
            else:
                btn.label = "O"
        btn.disabled = True

    def _embed(self, result: str = "", winner_mark: str = "") -> discord.Embed:
        board = self.board
        rows = []
        for r in range(3):
            cells = []
            for c in range(3):
                v = board[r * 3 + c]
                if v == "X":
                    cells.append(self.x_str)
                elif v == "O":
                    cells.append(self.o_str)
                else:
                    cells.append("▫️")
            rows.append("> " + "  ".join(cells))
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        mark_icon = lambda m: self.x_str if m == "X" else self.o_str
        if self.done and result == "win":
            winner = self.player_x if winner_mark == "X" else self.player_o
            title = f"{E('al_party', '🎉')} 𝐆𝐀𝐌𝐄 𝐎𝐕𝐄𝐑 — {winner_mark} 𝐖𝐈𝐍𝐒!"
            color = 0xFACC15
            desc = (
                f"🏆 **Winner:** {winner.mention} {mark_icon(winner_mark)}\n"
                f"🎁 **Reward:** `+30 XP` (winner) • `+10 XP` (runner-up)"
            )
        elif self.done and result == "draw":
            title = "🤝 𝐃𝐑𝐀𝐖!"
            color = 0x64748B
            desc = "**Well played!** Nobody wins this round — both players receive `+15 XP`."
        else:
            title = f"{self.x_str} 𝐓𝐈𝐂 𝐓𝐀𝐂 𝐓𝐎𝐄 {self.o_str}"
            color = 0x2F7CF6
            current = self.player_x if self.turn == "X" else self.player_o
            icon = mark_icon(self.turn)
            if self.turn == "O" and self.bot_o:
                turn_txt = f"**Turn:** {current.mention} `(Bot)` {icon} — *thinking...*"
            else:
                turn_txt = f"**Turn:** {current.mention} {icon}"
            desc = (
                f"**Players**\n"
                f"{self.x_str} {self.player_x.mention}  •  {self.o_str} {self.player_o.mention}\n\n"
                f"{turn_txt}"
            )
        emb = discord.Embed(
            title=title,
            description="\n".join(rows) + f"\n\n{desc}",
            color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_footer(text=_clean_footer(self.guild, "Tic-Tac-Toe"))
        return emb

    def _make_cb(self, idx: int):
        async def _cb(interaction: discord.Interaction):
            if self.done:
                await interaction.response.send_message("This match has already ended.", ephemeral=True)
                return
            if interaction.user.id not in (self.player_x.id, self.player_o.id):
                await interaction.response.send_message("This match belongs to the two players only.", ephemeral=True)
                return
            mark = "X" if interaction.user.id == self.player_x.id else "O"
            if mark != self.turn:
                name = "X" if self.turn == "X" else "O"
                await interaction.response.send_message(f"Not your turn — waiting for **{name}**.", ephemeral=True)
                return
            if self.board[idx]:
                await interaction.response.send_message("That cell is already taken.", ephemeral=True)
                return
            self.board[idx] = mark
            self._apply_btn_mark(self.buttons[idx], mark)
            winner, line = _ttt_winner(self.board)
            if winner:
                self.done = True
                for b in self.buttons:
                    b.disabled = True
                if winner == "draw":
                    emb = self._embed("draw")
                    try:
                        await interaction.response.edit_message(embed=emb, view=self)
                    except Exception:
                        pass
                    await _award_xp(self.player_x, 15, self.channel)
                    await _award_xp(self.player_o, 15, self.channel)
                else:
                    for i in line:
                        self.buttons[i].style = discord.ButtonStyle.primary
                    emb = self._embed("win", winner)
                    try:
                        await interaction.response.edit_message(embed=emb, view=self)
                    except Exception:
                        pass
                    win_member = self.player_x if winner == "X" else self.player_o
                    lose_member = self.player_o if winner == "X" else self.player_x
                    await _award_xp(win_member, 30, self.channel)
                    await _award_xp(lose_member, 10, self.channel)
            else:
                self.turn = "O" if self.turn == "X" else "X"
                try:
                    await interaction.response.edit_message(embed=self._embed(), view=self)
                except Exception:
                    pass
                if self.turn == "O" and self.bot_o:
                    self._bot_task = asyncio.create_task(self._bot_turn())
        return _cb

    async def _bot_turn(self):
        try:
            await asyncio.sleep(0.9)
            if self.done or self.turn != "O":
                return
            idx = _ttt_best_move(self.board, "O", "X")
            if idx < 0 or self.board[idx]:
                return
            self.board[idx] = "O"
            self._apply_btn_mark(self.buttons[idx], "O")
            winner, line = _ttt_winner(self.board)
            if winner:
                self.done = True
                for b in self.buttons:
                    b.disabled = True
                if winner == "draw":
                    emb = self._embed("draw")
                else:
                    for i in line:
                        self.buttons[i].style = discord.ButtonStyle.primary
                    emb = self._embed("win", winner)
                if self.message is not None:
                    try:
                        await self.message.edit(embed=emb, view=self)
                    except Exception:
                        pass
                if winner == "draw":
                    await _award_xp(self.player_x, 15, self.channel)
                    await _award_xp(self.player_o, 15, self.channel)
                else:
                    win_member = self.player_x if winner == "X" else self.player_o
                    lose_member = self.player_o if winner == "X" else self.player_x
                    await _award_xp(win_member, 30, self.channel)
                    await _award_xp(lose_member, 10, self.channel)
            else:
                self.turn = "X"
                if self.message is not None:
                    try:
                        await self.message.edit(embed=self._embed(), view=self)
                    except Exception:
                        pass
        except Exception as e:
            print(f"[!] tictactoe bot move failed: {e}", flush=True)

    async def on_timeout(self):
        if self.done:
            return
        self.done = True
        for b in self.buttons:
            b.disabled = True
        if self.message is not None:
            try:
                emb = discord.Embed(
                    title="⌛ 𝐌𝐀𝐓𝐂𝐇 𝐓𝐈𝐌𝐄𝐃 𝐎𝐔𝐓",
                    description="No move was made in time — this match has been cancelled.\nStart a new one with `/tictactoe`.",
                    color=0x64748B,
                )
                emb.set_footer(text=_clean_footer(self.guild, "Tic-Tac-Toe"))
                await self.message.edit(embed=emb, view=self)
            except Exception:
                pass


@app_commands.command(name="tictactoe", description="Challenge a member to Tic-Tac-Toe and earn XP")
@app_commands.describe(opponent="Member to challenge (mention the bot to play against AI)")
async def tictactoe_cmd(interaction: discord.Interaction, opponent: discord.Member):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This command can only be used inside a server.", ephemeral=True)
        return
    starter = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
    if starter is None:
        await interaction.response.send_message("Could not find your member profile.", ephemeral=True)
        return
    if opponent.id == starter.id:
        await interaction.response.send_message("You cannot challenge yourself — mention another member.", ephemeral=True)
        return
    view = TicTacToeView(guild, interaction.channel, starter, opponent)
    try:
        if opponent.bot:
            challenge_txt = (
                f"{starter.mention} challenged **{opponent.display_name}** to Tic-Tac-Toe "
                f"{view.x_str} vs {view.o_str} — AI opponent"
            )
        else:
            challenge_txt = (
                f"{opponent.mention} — {starter.mention} challenged you to Tic-Tac-Toe "
                f"{view.x_str} vs {view.o_str}"
            )
        await interaction.response.send_message(
            content=challenge_txt,
            embed=view._embed(),
            view=view,
            allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
        )
        view.message = await interaction.original_response()
    except Exception as e:
        print(f"[!] tictactoe failed: {e}", flush=True)


_SMALLCAPS_MAP = str.maketrans({
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g",
    "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k", "ʟ": "l", "ᴍ": "m", "ɴ": "n",
    "ᴏ": "o", "ᴘ": "p", "ǫ": "q", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u",
    "ᴠ": "v", "ᴡ": "w", "ʏ": "y", "ᴢ": "z", "０": "0", "１": "1", "２": "2",
    "３": "3", "４": "4", "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
})


def _norm_name(text: str) -> str:
    return (text or "").translate(_SMALLCAPS_MAP).lower()


def _public_chat_channels(guild) -> list:
    """All public chat channels (community / content / minecraft) where slowmode applies."""
    if guild is None:
        return []
    excluded_cats = ("staff", "ticket", "information", "info", "private", "log", "boost", "application")
    out = []
    for ch in getattr(guild, "text_channels", []):
        cat = _norm_name(getattr(getattr(ch, "category", None), "name", "") or "")
        if any(x in cat for x in excluded_cats):
            continue
        lname = _norm_name(ch.name or "")
        if any(x in lname for x in ("mod-log", "modlog", "bot-state", "staff", "ticket", "boost", "welcome", "rules", "announcement", "new-video", "social", "member")):
            continue
        out.append(ch)
    return out


class SlowmodeGroup(app_commands.Group):
    def __init__(self):
        super().__init__(name="slowmode", description="Slowmode on/off for every public chat channel")

    def _allowed(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            return False
        member = _staff_member(interaction)
        return _can_manage_mod(member, "manage_channels") or _is_staff(member)

    @app_commands.command(name="on", description="Enable slowmode on all public chat channels")
    @app_commands.describe(seconds="Slowmode duration in seconds (1-21600)")
    async def on(self, interaction: discord.Interaction, seconds: int):
        if not self._allowed(interaction):
            await interaction.response.send_message("❌ Only staff can change slowmode.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        seconds = max(1, min(21600, int(seconds)))
        guild = interaction.guild
        channels = _public_chat_channels(guild)
        done, failed = [], []
        for ch in channels:
            try:
                await ch.edit(slowmode_delay=seconds, reason=f"Slowmode by {interaction.user}")
                done.append(ch.name)
            except Exception as e:
                failed.append(f"{ch.name}: {e}")
        emb = discord.Embed(
            title="⏱️ 𝐒𝐋𝐎𝐖𝐌𝐎𝐃𝐄 𝐎𝐍",
            description=f"Applied **{_fmt_duration(seconds)}** slowmode to **{len(done)}** public channel(s)."
                        + (f"\nFailed: **{len(failed)}**" if failed else ""),
            color=0x22C55E,
        )
        if done:
            emb.add_field(name="Channels", value=", ".join(f"`{n}`" for n in done[:20])[:1000], inline=False)
        emb.set_footer(text=_clean_footer(guild, "Slowmode"))
        await interaction.followup.send(embed=emb, ephemeral=True)

    @app_commands.command(name="off", description="Disable slowmode on all public chat channels")
    async def off(self, interaction: discord.Interaction):
        if not self._allowed(interaction):
            await interaction.response.send_message("❌ Only staff can change slowmode.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        channels = _public_chat_channels(guild)
        done, failed = [], []
        for ch in channels:
            try:
                await ch.edit(slowmode_delay=0, reason=f"Slowmode off by {interaction.user}")
                done.append(ch.name)
            except Exception as e:
                failed.append(f"{ch.name}: {e}")
        emb = discord.Embed(
            title="✅ 𝐒𝐋𝐎𝐖𝐌𝐎𝐃𝐄 𝐎𝐅𝐅",
            description=f"Disabled slowmode on **{len(done)}** public channel(s)."
                        + (f"\nFailed: **{len(failed)}**" if failed else ""),
            color=0x2F7CF6,
        )
        if done:
            emb.add_field(name="Channels", value=", ".join(f"`{n}`" for n in done[:20])[:1000], inline=False)
        emb.set_footer(text=_clean_footer(guild, "Slowmode"))
        await interaction.followup.send(embed=emb, ephemeral=True)


# ----- Application letter icons (bot-level emojis, no server emojis needed) -----
_LETTER_IDS = {
    "A": "1588455185364160603", "B": "1588455193413025878", "C": "1588455200731959464",
    "D": "1588455209028288573", "E": "1588455217425547456", "F": "1588455225528688781",
    "G": "1588455233506377770", "H": "1588455241055998102", "I": "1588455249801379870",
    "J": "1588455260391739392", "K": "1588455268021313647", "L": "1588455277068419164",
    "M": "1588455287520633046", "N": "1588455294864986203", "O": "1588455302708207616",
    "P": "1588455311306395812", "Q": "1588455320764686437", "R": "1588455328025153588",
    "S": "1588455335654592653", "T": "1588455346089754795", "U": "1588455354952458240",
    "V": "1588455364305756391", "W": "1588455372426051584", "X": "1588455382169419877",
    "Y": "1588455391145103502", "Z": "1588455405065994270",
}


def _letter_emoji(ch: str) -> str:
    ch = (ch or "").upper()
    eid = _LETTER_IDS.get(ch)
    if eid:
        return f"<:letter_{ch.lower()}:{eid}>"
    return ch


def _letter_partial(ch: str):
    ch = (ch or "").upper()
    eid = _LETTER_IDS.get(ch)
    if not eid:
        return None
    try:
        return discord.PartialEmoji(name=f"letter_{ch.lower()}", id=int(eid))
    except Exception:
        return None


def _word_letters(word: str, sep: str = " ") -> str:
    return sep.join(_letter_emoji(c) for c in (word or "").upper() if c.isalpha())


async def _ai_json(system: str, user: str, max_tokens: int = 400, timeout: int = 30):
    raw = await chat_completion(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.9, top_p=0.9, max_tokens=max_tokens, timeout=timeout,
    )
    text = clean_final_reply(raw).strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    first_obj = text.find("{")
    first_arr = text.find("[")
    if first_arr != -1 and (first_obj == -1 or first_arr < first_obj):
        start = first_arr
        end = text.rfind("]")
    else:
        start = first_obj
        end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("AI response did not contain JSON")
    return json.loads(text[start:end + 1])


# ----- Unscramble -----
UNSCRAMBLE_BANK = [
    ("Creeper", "Green silent mob that explodes when it gets close", "Mob"),
    ("Diamond", "Shiny blue gem used for the strongest classic gear", "Item"),
    ("Enderman", "Tall dark mob that teleports and hates water", "Mob"),
    ("Obsidian", "Very hard purple-black block used for Nether portals", "Block"),
    ("Netherite", "Strongest gear material found in the Nether", "Item"),
    ("Villager", "Trades emeralds for useful items", "Mob"),
    ("Enchanting", "Table used with lapis and XP to power up gear", "Block"),
    ("Redstone", "Dust that powers circuits and machines", "Item"),
    ("Elytra", "Wings you wear in the chest slot to glide", "Item"),
    ("Beacon", "Shines a beam into the sky and gives nearby buffs", "Block"),
    ("Axolotl", "Cute pink aquatic mob that helps in fights", "Mob"),
    ("Totem", "Of Undying — saves you from death once", "Item"),
    ("Piston", "Pushes blocks when powered by redstone", "Block"),
    ("Furnace", "Smelts ores and cooks food", "Block"),
    ("Shulker", "Box that keeps items safe when broken", "Item"),
    ("Warden", "Blind deep dark boss that hunts by sound", "Mob"),
    ("Pumpkin", "Orange block carved into a spooky face", "Block"),
    ("Trident", "Three-pronged weapon dropped by Drowned", "Item"),
    ("Ghast", "Big white Nether mob that shoots fireballs", "Mob"),
    ("Piglin", "Nether mob that loves gold ingots", "Mob"),
]


def _shuffle_word(word: str) -> str:
    letters = list(word.upper())
    if len(letters) < 3:
        return word.upper()
    for _ in range(8):
        shuffled = letters[:]
        random.shuffle(shuffled)
        if "".join(shuffled) != "".join(letters):
            return "".join(shuffled)
    return "".join(reversed(letters))


async def _ai_unscramble_data():
    try:
        recent = [str(x) for x in (STATE.get("unscramble_recent") or [])][-15:]
        system = (
            "You create a Minecraft word unscramble challenge.\n"
            "Reply with ONLY valid JSON, no markdown.\n"
            'Format: {"answer": "Creeper", "hint": "Green silent mob that explodes when close", "category": "Mob"}\n'
            "Rules: answer is ONE real Minecraft mob/item/block/biome word (letters only, 4-11 letters). "
            "hint is one clear English sentence (max 100 chars) that describes it without using the word. "
            "category is Mob, Item, Block or Biome."
        )
        user = "Create one fresh challenge now. Avoid: " + (", ".join(recent) if recent else "none")
        data = await _ai_json(system, user, max_tokens=160)
        answer = re.sub(r"[^A-Za-z]", "", str(data.get("answer") or ""))
        hint = str(data.get("hint") or "").strip()[:120]
        category = str(data.get("category") or "Minecraft").strip().title()[:20]
        if 4 <= len(answer) <= 11 and len(hint) >= 8:
            recent.append(answer)
            STATE["unscramble_recent"] = recent[-20:]
            save_state(STATE)
            return answer.upper(), hint, category
    except Exception as e:
        print(f"[!] AI unscramble failed, using local bank: {e}", flush=True)
    answer, hint, category = random.choice(UNSCRAMBLE_BANK)
    return answer.upper(), hint, category


class UnscrambleGuessModal(discord.ui.Modal, title="Unscramble — Your Guess"):
    def __init__(self, view):
        super().__init__(timeout=60)
        self.view_ref = view
        self.word_input = discord.ui.TextInput(
            label="Type the unscrambled word", placeholder="e.g. CREEPER",
            min_length=2, max_length=20, required=True,
        )
        self.add_item(self.word_input)

    async def on_submit(self, interaction: discord.Interaction):
        await self.view_ref.handle_guess(interaction, str(self.word_input.value))


class UnscrambleView(discord.ui.View):
    def __init__(self, guild, channel, answer: str, scrambled: str, hint: str, category: str, started_at: float):
        super().__init__(timeout=60)
        self.guild = guild
        self.channel = channel
        self.answer = answer
        self.scrambled = scrambled
        self.hint = hint
        self.category = category
        self.started_at = started_at
        self.done = False
        self.message = None
        self.animating = False
        guess_btn = discord.ui.Button(label="Guess Answer", style=discord.ButtonStyle.primary)
        em = _inv_partial(guild, "mc_guess")
        if em is not None:
            guess_btn.emoji = em
        guess_btn.callback = self._open_modal
        self.guess_btn = guess_btn
        self.add_item(guess_btn)

    def _embed(self) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        emb = discord.Embed(
            title=f"{E('mc_guess', '🔤')} 𝐔𝐍𝐒𝐂𝐑𝐀𝐌𝐁𝐋𝐄",
            description=(
                f"## {_word_letters(self.scrambled)}\n\n"
                f"**Hint:** {self.hint}\n\n"
                f"{E('heart_rainbow', '💖')} **Open to everyone** — click **Guess Answer** and type the word. "
                f"First correct answer wins!"
            ),
            color=0x6366F1,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.add_field(name="Category", value=f"`{self.category}`", inline=True)
        emb.add_field(name="Letters", value=f"`{len(self.scrambled)}`", inline=True)
        emb.add_field(name="Time Limit", value="`60 seconds`", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "Unscramble • Type your answer to win XP"))
        return emb

    def _win_embed(self, winner, xp: int, bonus: int, elapsed: float, frame: int = 0) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        answer_art = _word_letters(self.answer)
        if frame == 0:
            title = f"{E('al_sparkles', '✨')} 𝐔𝐍𝐒𝐂𝐑𝐀𝐌𝐁𝐋𝐈𝐍𝐆..."
            desc = f"## {answer_art}\n\n> Decoding the word..."
            color = 0x6366F1
        elif frame == 1:
            title = f"{E('al_party', '🎉')} 𝐔𝐍𝐒𝐂𝐑𝐀𝐌𝐁𝐋𝐄𝐃! {E('al_party', '🎉')}"
            desc = (
                f"## {answer_art}\n\n"
                f"{E('inv_top', '🏆')} **Winner:** {winner.mention}\n"
                f"⏱️ **Time:** `{elapsed:.1f}s` • ⚡ **Speed Bonus:** `+{bonus} XP`\n"
                f"🎁 **Reward:** **+{xp} XP**"
            )
            color = 0x22C55E
        else:
            title = f"{E('al_party', '🎉')} 𝐕𝐈𝐂𝐓𝐎𝐑𝐘! {E('heart_rainbow', '💖')}"
            desc = (
                f"## {answer_art}\n\n"
                f"{E('al_trophy', '🏆')} **{winner.mention}** unscrambled it first!\n"
                f"⏱️ `{elapsed:.1f}s` • ⚡ `+{bonus} XP` bonus • 🎁 **+{xp} XP** total\n\n"
                f"> {E('a_verified', '✅')} **{self.answer.title()}** — {self.hint}"
            )
            color = 0xFACC15
        emb = discord.Embed(
            title=title, description=desc, color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.set_thumbnail(url=winner.display_avatar.url)
        emb.set_footer(text=_clean_footer(self.guild, "Unscramble • Round Complete"))
        return emb

    async def _open_modal(self, interaction: discord.Interaction):
        if self.done:
            await interaction.response.send_message("This round has already ended.", ephemeral=True)
            return
        await interaction.response.send_modal(UnscrambleGuessModal(self))

    async def handle_guess(self, interaction: discord.Interaction, raw: str):
        if self.done:
            await interaction.response.send_message("This round has already ended.", ephemeral=True)
            return
        guess = re.sub(r"[^A-Za-z]", "", raw or "").upper()
        if guess != self.answer:
            await interaction.response.send_message(
                f"❌ **{raw.strip()[:30]}** is not correct — try again!", ephemeral=True
            )
            return
        self.done = True
        self.animating = True
        self.guess_btn.disabled = True
        elapsed = max(0.0, time.time() - self.started_at)
        bonus = max(0, int((50.0 - elapsed) / 5.0))
        xp = 20 + bonus
        await interaction.response.send_message(
            f"🎉 Correct! **{self.answer.title()}** — **+{xp} XP** earned.", ephemeral=True
        )
        if self.message is not None:
            try:
                await self.message.edit(embed=self._win_embed(interaction.user, xp, bonus, elapsed, 0), view=self)
                await asyncio.sleep(0.45)
                await self.message.edit(embed=self._win_embed(interaction.user, xp, bonus, elapsed, 1), view=self)
                await asyncio.sleep(0.45)
                await self.message.edit(embed=self._win_embed(interaction.user, xp, bonus, elapsed, 2), view=self)
            except Exception:
                pass
        self.animating = False
        await _award_xp(interaction.user, xp, self.channel)

    async def on_timeout(self):
        if self.done:
            return
        self.done = True
        self.guess_btn.disabled = True
        if self.message is not None:
            try:
                E = lambda n, d: _inv_emoji(self.guild, n, d)
                emb = discord.Embed(
                    title="⌛ 𝐓𝐈𝐌𝐄 𝐔𝐏",
                    description=(
                        f"Nobody unscrambled the word in time.\n\n"
                        f"**Answer:** ## {_word_letters(self.answer)}\n"
                        f"Start a new round with `/unscramble`."
                    ),
                    color=0x64748B,
                    timestamp=datetime.datetime.now(datetime.timezone.utc),
                )
                emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
                emb.set_footer(text=_clean_footer(self.guild, "Unscramble"))
                await self.message.edit(embed=emb, view=self)
            except Exception:
                pass


@app_commands.command(name="unscramble", description="Unscramble the Minecraft word — open to everyone, first correct guess wins!")
async def unscramble_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This game can only be played inside a server.", ephemeral=True)
        return
    await interaction.response.defer()
    try:
        answer, hint, category = await _ai_unscramble_data()
        scrambled = _shuffle_word(answer)
        view = UnscrambleView(guild, interaction.channel, answer, scrambled, hint, category, time.time())
        view.message = await interaction.followup.send(embed=view._embed(), view=view, wait=True)
    except Exception as e:
        print(f"[!] unscramble failed: {e}", flush=True)
        await interaction.followup.send(f"Could not start Unscramble: {e}", ephemeral=True)


# ----- Math Rush -----
def _local_math_question():
    a = random.randint(11, 49)
    b = random.randint(3, 19)
    op = random.choice(["+", "×", "-"])
    if op == "+":
        ans = a + b
        q = f"{a} + {b}"
    elif op == "×":
        a = random.randint(3, 19)
        b = random.randint(3, 15)
        ans = a * b
        q = f"{a} × {b}"
    else:
        a = random.randint(20, 99)
        b = random.randint(2, 19)
        ans = a - b
        q = f"{a} − {b}"
    wrong = set()
    while len(wrong) < 3:
        delta = random.choice([-1, 1, -2, 2, -3, 3, 10, -10])
        cand = ans + delta
        if cand == ans or cand < 0 or cand in wrong:
            continue
        wrong.add(cand)
    return q, int(ans), [int(x) for x in wrong]


async def _ai_math_data():
    try:
        system = (
            "You create quick mental-math questions for a Discord race.\n"
            "Reply with ONLY valid JSON, no markdown.\n"
            'Format: {"question": "17 × 6", "answer": 102, "wrong": [96, 108, 112]}\n'
            "Rules: simple arithmetic (+, -, ×) with whole numbers, answer between 1 and 500, "
            "question max 20 chars, exactly 3 plausible wrong integer answers, all different from the answer."
        )
        data = await _ai_json(system, "Create one fresh quick math question now.", max_tokens=140)
        q = str(data.get("question") or "").strip()[:30]
        ans = int(data.get("answer"))
        wrong = []
        for x in (data.get("wrong") or []):
            xi = int(x)
            if xi != ans and xi >= 0 and xi not in wrong:
                wrong.append(xi)
        if q and 0 <= ans <= 10000 and len(wrong) >= 3:
            return q, ans, wrong[:3]
    except Exception as e:
        print(f"[!] AI math failed, using local: {e}", flush=True)
    return _local_math_question()


class MathRushView(discord.ui.View):
    def __init__(self, guild, channel, question: str, answer: int, options, started_at: float):
        super().__init__(timeout=25)
        self.guild = guild
        self.channel = channel
        self.question = question
        self.answer = int(answer)
        self.options = options
        self.started_at = started_at
        self.done = False
        self.attempted: set[int] = set()
        self.message = None
        guess_em = _inv_partial(guild, "mc_guess")
        for i, opt in enumerate(options):
            btn = discord.ui.Button(label=str(opt), style=discord.ButtonStyle.primary, row=i // 2)
            if guess_em is not None:
                btn.emoji = guess_em
            btn.callback = self._make_cb(int(opt))
            self.add_item(btn)

    def _embed(self) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        emb = discord.Embed(
            title=f"{E('al_sparkles', '⚡')} 𝐌𝐀𝐓𝐇 𝐑𝐔𝐒𝐇",
            description=(
                f"## {self.question} = ?\n\n"
                f"{E('heart_rainbow', '💖')} **Open to everyone** — pick the correct answer fast! "
                f"First correct answer wins."
            ),
            color=0x0EA5E9,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.add_field(name="Time Limit", value="`25 seconds`", inline=True)
        emb.add_field(name="Reward", value="`+10 XP + Speed Bonus`", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "Math Rush • Wrong options get locked"))
        return emb

    def _make_cb(self, opt: int):
        async def _cb(interaction: discord.Interaction):
            if interaction.user.bot:
                return
            if self.done:
                await interaction.response.send_message("This round has already ended.", ephemeral=True)
                return
            if interaction.user.id in self.attempted:
                await interaction.response.send_message("You already tried this round — wait for the next one.", ephemeral=True)
                return
            self.attempted.add(interaction.user.id)
            E = lambda n, d: _inv_emoji(self.guild, n, d)
            if opt != self.answer:
                for item in self.children:
                    if isinstance(item, discord.ui.Button) and item.label == str(opt):
                        item.style = discord.ButtonStyle.danger
                        item.disabled = True
                await interaction.response.send_message(f"❌ **{opt}** is not correct — try again next round!", ephemeral=True)
                try:
                    await interaction.message.edit(view=self)
                except Exception:
                    pass
                return
            self.done = True
            elapsed = max(0.0, time.time() - self.started_at)
            bonus = max(0, int((20.0 - elapsed) / 2.5))
            xp = 10 + bonus
            for item in self.children:
                item.disabled = True
                if isinstance(item, discord.ui.Button) and item.label == str(self.answer):
                    item.style = discord.ButtonStyle.success
            emb = discord.Embed(
                title=f"{E('a_verified', '✅')} 𝐂𝐎𝐑𝐑𝐄𝐂𝐓! {E('al_party', '🎉')}",
                description=(
                    f"## {self.question} = {self.answer}\n\n"
                    f"{E('inv_top', '🏆')} **Winner:** {interaction.user.mention}\n"
                    f"⏱️ **Time:** `{elapsed:.1f}s` • ⚡ **Speed Bonus:** `+{bonus} XP`\n"
                    f"🎁 **Reward:** **+{xp} XP**"
                ),
                color=0x22C55E,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
            emb.set_thumbnail(url=interaction.user.display_avatar.url)
            emb.set_footer(text=_clean_footer(self.guild, "Math Rush • Round Complete"))
            try:
                await interaction.response.edit_message(embed=emb, view=self)
            except Exception:
                pass
            await _award_xp(interaction.user, xp, self.channel)
        return _cb

    async def on_timeout(self):
        if self.done:
            return
        self.done = True
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                emb = discord.Embed(
                    title="⌛ 𝐓𝐈𝐌𝐄 𝐔𝐏",
                    description=f"Nobody answered in time.\n\n**Correct answer:** **{self.answer}**\nStart a new round with `/mathrush`.",
                    color=0x64748B,
                )
                emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
                emb.set_footer(text=_clean_footer(self.guild, "Math Rush"))
                await self.message.edit(embed=emb, view=self)
            except Exception:
                pass


@app_commands.command(name="mathrush", description="Quick math race — open to everyone, first correct answer wins!")
async def mathrush_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This game can only be played inside a server.", ephemeral=True)
        return
    await interaction.response.defer()
    try:
        q, ans, wrong = await _ai_math_data()
        options = [ans] + list(wrong)
        random.shuffle(options)
        view = MathRushView(guild, interaction.channel, q, ans, options, time.time())
        view.message = await interaction.followup.send(embed=view._embed(), view=view, wait=True)
    except Exception as e:
        print(f"[!] mathrush failed: {e}", flush=True)
        await interaction.followup.send(f"Could not start Math Rush: {e}", ephemeral=True)


# ----- Guess the Mob (Emoji Riddles) -----
GUESS_MOB_BANK = [
    ("👁️🟣", "Enderman", "Tall dark mob that teleports and hates water", "Mob", ["Creeper", "Zombie", "Skeleton"]),
    ("💥🟢", "Creeper", "Green silent mob that explodes when close", "Mob", ["Slime", "Zombie", "Spider"]),
    ("🔥😭", "Ghast", "Big white Nether mob that shoots fireballs", "Mob", ["Blaze", "Wither", "Phantom"]),
    ("🦯🌑", "Warden", "Blind deep dark boss that hunts by sound", "Mob", ["Wither", "Enderman", "Golem"]),
    ("🐝🌻", "Bee", "Small yellow mob that pollinates flowers", "Mob", ["Parrot", "Bat", "Axolotl"]),
    ("🦎💧", "Axolotl", "Cute pink aquatic mob that helps you fight", "Mob", ["Dolphin", "Squid", "Turtle"]),
    ("🐷⚱️", "Piglin", "Nether mob that adores gold ingots", "Mob", ["Villager", "Hoglin", "Zombified Piglin"]),
    ("🐺🦴", "Wolf", "Tamed with bones and protects its owner", "Mob", ["Fox", "Cat", "Dog"]),
    ("🧟💚", "Zombie", "Common undead mob that spawns at night", "Mob", ["Husk", "Drowned", "Skeleton"]),
    ("🏹💀", "Skeleton", "Bone-shooting mob that burns in sunlight", "Mob", ["Stray", "Zombie", "Wither Skeleton"]),
    ("🕷️🧵", "Spider", "Climbs walls and drops string", "Mob", ["Cave Spider", "Silverfish", "Endermite"]),
    ("⚡🐉", "Ender Dragon", "Final boss fought in the End dimension", "Boss", ["Wither", "Warden", "Elder Guardian"]),
]


async def _ai_guessmob_data():
    try:
        recent = [str(x) for x in (STATE.get("guessmob_recent") or [])][-15:]
        system = (
            "You create Minecraft emoji guessing riddles.\n"
            "Reply with ONLY valid JSON, no markdown.\n"
            'Format: {"emojis": "👁️🟣", "answer": "Enderman", "hint": "Tall dark mob that teleports", '
            '"category": "Mob", "wrong": ["Creeper", "Zombie", "Skeleton"]}\n'
            "Rules: emojis are 2-4 fitting emojis (no text, no spoilers), answer is one real Minecraft mob/item/block/boss, "
            "hint is one short English sentence without the answer, wrong has exactly 3 other real Minecraft things from the same category."
        )
        user = "Create one fresh riddle now. Avoid: " + (", ".join(recent) if recent else "none")
        data = await _ai_json(system, user, max_tokens=200)
        emojis = str(data.get("emojis") or "").strip()[:24]
        answer = str(data.get("answer") or "").strip()[:40]
        hint = str(data.get("hint") or "").strip()[:120]
        category = str(data.get("category") or "Mob").strip().title()[:20]
        wrong = []
        for w in (data.get("wrong") or []):
            w = str(w).strip()[:40]
            if w and w.lower() != answer.lower() and w.lower() not in [x.lower() for x in wrong]:
                wrong.append(w)
        if emojis and len(answer) >= 2 and len(hint) >= 8 and len(wrong) >= 3:
            recent.append(answer)
            STATE["guessmob_recent"] = recent[-20:]
            save_state(STATE)
            return emojis, answer, hint, category, wrong[:3]
    except Exception as e:
        print(f"[!] AI guessmob failed, using local bank: {e}", flush=True)
    emojis, answer, hint, category, wrong = random.choice(GUESS_MOB_BANK)
    return emojis, answer, hint, category, list(wrong)


class GuessMobView(discord.ui.View):
    def __init__(self, guild, channel, emojis: str, answer: str, hint: str, category: str, options, started_at: float):
        super().__init__(timeout=45)
        self.guild = guild
        self.channel = channel
        self.emojis = emojis
        self.answer = answer
        self.hint = hint
        self.category = category
        self.options = options
        self.started_at = started_at
        self.done = False
        self.attempted: set[int] = set()
        self.message = None
        guess_em = _inv_partial(guild, "mc_guess")
        for i, opt in enumerate(options):
            btn = discord.ui.Button(label=opt, style=discord.ButtonStyle.primary, row=i // 2)
            if guess_em is not None:
                btn.emoji = guess_em
            btn.callback = self._make_cb(opt)
            self.add_item(btn)

    def _embed(self) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        emb = discord.Embed(
            title=f"{E('mc_guess', '🎭')} 𝐆𝐔𝐄𝐒𝐒 𝐓𝐇𝐄 𝐌𝐎𝐁",
            description=(
                f"# {self.emojis}\n\n"
                f"**Hint:** {self.hint}\n\n"
                f"{E('heart_rainbow', '💖')} **Open to everyone** — who or what is this? "
                f"First correct answer wins!"
            ),
            color=0x8B5CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.add_field(name="Category", value=f"`{self.category}`", inline=True)
        emb.add_field(name="Time Limit", value="`45 seconds`", inline=True)
        emb.add_field(name="Reward", value="`+15 XP + Speed Bonus`", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "Emoji Riddle • Wrong options get locked"))
        return emb

    def _make_cb(self, opt):
        async def _cb(interaction: discord.Interaction):
            if interaction.user.bot:
                return
            if self.done:
                await interaction.response.send_message("This round has already ended.", ephemeral=True)
                return
            if interaction.user.id in self.attempted:
                await interaction.response.send_message("You already tried this round — wait for the next one.", ephemeral=True)
                return
            self.attempted.add(interaction.user.id)
            E = lambda n, d: _inv_emoji(self.guild, n, d)
            if opt != self.answer:
                for item in self.children:
                    if isinstance(item, discord.ui.Button) and item.label == opt:
                        item.style = discord.ButtonStyle.danger
                        item.disabled = True
                await interaction.response.send_message(f"❌ **{opt}** is not correct — try again next round!", ephemeral=True)
                try:
                    await interaction.message.edit(view=self)
                except Exception:
                    pass
                return
            self.done = True
            elapsed = max(0.0, time.time() - self.started_at)
            bonus = max(0, int((38.0 - elapsed) / 3.0))
            xp = 15 + bonus
            for item in self.children:
                item.disabled = True
                if isinstance(item, discord.ui.Button) and item.label == self.answer:
                    item.style = discord.ButtonStyle.success
            emb = discord.Embed(
                title=f"{E('a_verified', '✅')} 𝐂𝐎𝐑𝐑𝐄𝐂𝐓! {E('al_party', '🎉')}",
                description=(
                    f"# {self.emojis}\n\n"
                    f"## {self.answer}\n\n"
                    f"{E('inv_top', '🏆')} **Winner:** {interaction.user.mention}\n"
                    f"⏱️ **Time:** `{elapsed:.1f}s` • ⚡ **Speed Bonus:** `+{bonus} XP`\n"
                    f"🎁 **Reward:** **+{xp} XP**"
                ),
                color=0x22C55E,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
            emb.set_thumbnail(url=interaction.user.display_avatar.url)
            emb.set_footer(text=_clean_footer(self.guild, "Guess the Mob • Round Complete"))
            try:
                await interaction.response.edit_message(embed=emb, view=self)
            except Exception:
                pass
            await _award_xp(interaction.user, xp, self.channel)
        return _cb

    async def on_timeout(self):
        if self.done:
            return
        self.done = True
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                emb = discord.Embed(
                    title="⌛ 𝐓𝐈𝐌𝐄 𝐔𝐏",
                    description=f"Nobody guessed in time.\n\n**Answer:** **{self.answer}**\nStart a new round with `/guessmob`.",
                    color=0x64748B,
                )
                emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
                emb.set_footer(text=_clean_footer(self.guild, "Guess the Mob"))
                await self.message.edit(embed=emb, view=self)
            except Exception:
                pass


@app_commands.command(name="guessmob", description="Emoji riddle — guess the Minecraft mob! Open to everyone.")
async def guessmob_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This game can only be played inside a server.", ephemeral=True)
        return
    await interaction.response.defer()
    try:
        emojis, answer, hint, category, wrong = await _ai_guessmob_data()
        options = [answer] + list(wrong)
        random.shuffle(options)
        view = GuessMobView(guild, interaction.channel, emojis, answer, hint, category, options, time.time())
        view.message = await interaction.followup.send(embed=view._embed(), view=view, wait=True)
    except Exception as e:
        print(f"[!] guessmob failed: {e}", flush=True)
        await interaction.followup.send(f"Could not start Guess the Mob: {e}", ephemeral=True)


# ----- Trivia (AI, open to everyone) -----
TRIVIA_BANK = [
    {"question": "Which mob explodes when it gets close to a player?", "options": ["Creeper", "Zombie", "Skeleton", "Spider"], "answer": "Creeper", "category": "Minecraft"},
    {"question": "What material is used to craft a Nether portal frame?", "options": ["Obsidian", "Stone", "Iron", "Netherrack"], "answer": "Obsidian", "category": "Minecraft"},
    {"question": "Which item lets you glide through the air?", "options": ["Elytra", "Trident", "Crossbow", "Shield"], "answer": "Elytra", "category": "Minecraft"},
    {"question": "What do Piglins love to barter with?", "options": ["Gold Ingots", "Diamonds", "Emeralds", "Iron Ingots"], "answer": "Gold Ingots", "category": "Minecraft"},
    {"question": "Which dimension is home to the Enderman's boss?", "options": ["The End", "The Nether", "Overworld", "Deep Dark"], "answer": "The End", "category": "Minecraft"},
    {"question": "What is the strongest gear material in Minecraft?", "options": ["Netherite", "Diamond", "Iron", "Gold"], "answer": "Netherite", "category": "Minecraft"},
    {"question": "Which mob is tamed using bones?", "options": ["Wolf", "Cat", "Horse", "Parrot"], "answer": "Wolf", "category": "Minecraft"},
    {"question": "What does a Beacon need to activate?", "options": ["Nether Star", "Blaze Rod", "Eye of Ender", "Totem"], "answer": "Nether Star", "category": "Minecraft"},
    {"question": "What do you collect to enchant items at an Enchanting Table?", "options": ["Lapis Lazuli + XP", "Gold + XP", "Emeralds", "Redstone"], "answer": "Lapis Lazuli + XP", "category": "Minecraft"},
    {"question": "Which mob shoots fireballs in the Nether?", "options": ["Ghast", "Piglin", "Blaze", "Wither Skeleton"], "answer": "Ghast", "category": "Minecraft"},
]


async def _ai_trivia_questions(n: int = 5):
    try:
        system = (
            "You create a fun trivia quiz for a Minecraft Discord server.\n"
            "Reply with ONLY a valid JSON array, no markdown.\n"
            'Format: [{"question": "...", "options": ["A", "B", "C", "D"], "answer": "A", "category": "Minecraft"}]\n'
            f"Create exactly {n} questions. Mix Minecraft (majority) with general knowledge, movies and anime. "
            "Each question has 4 unique short options (max 40 chars), exactly one correct answer matching one option exactly, "
            "no emoji in options, friendly for all ages."
        )
        data = await _ai_json(system, f"Create {n} fresh trivia questions now.", max_tokens=900, timeout=40)
        if isinstance(data, dict):
            data = data.get("questions") or []
        out = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            q = str(item.get("question") or "").strip()[:200]
            opts = [str(x).strip()[:60] for x in (item.get("options") or []) if str(x).strip()]
            ans = str(item.get("answer") or "").strip()[:60]
            cat = str(item.get("category") or "Trivia").strip().title()[:20]
            if len(q) < 8 or len(opts) != 4 or ans not in opts:
                continue
            out.append({"question": q, "options": opts, "answer": ans, "category": cat})
            if len(out) >= n:
                break
        if len(out) >= min(3, n):
            return out[:n]
    except Exception as e:
        print(f"[!] AI trivia failed, using local bank: {e}", flush=True)
    return random.sample(TRIVIA_BANK, k=min(n, len(TRIVIA_BANK)))


class TriviaView(discord.ui.View):
    def __init__(self, guild, channel, questions):
        super().__init__(timeout=300)
        self.guild = guild
        self.channel = channel
        self.questions = questions
        self.index = 0
        self.current = questions[0]
        self.attempted: set[int] = set()
        self.solved = False
        self.winner = None
        self.winners_by_q: list[str] = []
        self.message = None
        self._build_question()

    def _header_embed(self, title: str, description: str, color: int) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        emb = discord.Embed(
            title=title, description=description, color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.add_field(name="Category", value=f"`{self.current.get('category', 'Trivia')}`", inline=True)
        emb.add_field(name="Question", value=f"`{self.index + 1}/{len(self.questions)}`", inline=True)
        emb.add_field(name="Reward", value="`+8 XP` per correct", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "Trivia • Open to everyone"))
        return emb

    def _question_embed(self) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        q = self.current
        emb = discord.Embed(
            title=f"{E('mc_guess', '🧠')} 𝐓𝐑𝐈𝐕𝐈𝐀  •  𝐐𝐔𝐄𝐒𝐓𝐈𝐎𝐍 {self.index + 1}/{len(self.questions)}",
            description=(
                f"## {q['question']}\n\n"
                f"{E('heart_rainbow', '💖')} **Open to everyone** — first correct answer wins `+8 XP`!"
            ),
            color=0x2F7CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.add_field(name="Category", value=f"`{q.get('category', 'Trivia')}`", inline=True)
        emb.add_field(name="Question", value=f"`{self.index + 1}/{len(self.questions)}`", inline=True)
        emb.add_field(name="Reward", value="`+8 XP`", inline=True)
        emb.set_footer(text=_clean_footer(self.guild, "Trivia • Wrong options get locked"))
        return emb

    def _build_question(self):
        self.clear_items()
        self.attempted = set()
        self.solved = False
        self.winner = None
        letters = ["A", "B", "C", "D"]
        for i, opt in enumerate(self.current["options"]):
            btn = discord.ui.Button(label=opt[:75], style=discord.ButtonStyle.primary, row=i // 2)
            le = _letter_partial(letters[i])
            if le is not None:
                btn.emoji = le
            btn.callback = self._make_answer_cb(opt)
            self.add_item(btn)

    def _build_next(self):
        self.clear_items()
        last = self.index >= len(self.questions) - 1
        btn = discord.ui.Button(
            label="See Results" if last else "Next Question",
            style=discord.ButtonStyle.success,
        )
        em = _inv_partial(self.guild, "a_link") or _inv_partial(self.guild, "al_party")
        if em is not None:
            btn.emoji = em
        btn.callback = self._next_cb
        self.add_item(btn)

    def _make_answer_cb(self, opt: str):
        async def _cb(interaction: discord.Interaction):
            if interaction.user.bot:
                return
            if self.solved:
                await interaction.response.send_message("This question has already been answered.", ephemeral=True)
                return
            if interaction.user.id in self.attempted:
                await interaction.response.send_message("You already tried this question — wait for the next one.", ephemeral=True)
                return
            self.attempted.add(interaction.user.id)
            E = lambda n, d: _inv_emoji(self.guild, n, d)
            ans = self.current["answer"]
            if opt != ans:
                for item in self.children:
                    if isinstance(item, discord.ui.Button) and item.label == opt[:75]:
                        item.style = discord.ButtonStyle.danger
                        item.disabled = True
                await interaction.response.send_message(f"❌ **{opt}** is not correct — try the next question!", ephemeral=True)
                try:
                    await interaction.message.edit(view=self)
                except Exception:
                    pass
                return
            self.solved = True
            self.winner = interaction.user
            xp = 8
            for item in self.children:
                item.disabled = True
                if isinstance(item, discord.ui.Button):
                    if item.label == ans[:75]:
                        item.style = discord.ButtonStyle.success
            self._build_next()
            emb = self._question_embed()
            emb.color = 0x22C55E
            emb.title = f"{E('a_verified', '✅')} 𝐂𝐎𝐑𝐑𝐄𝐂𝐓! {E('al_party', '🎉')}"
            emb.description = (
                f"## {self.current['question']}\n\n"
                f"**Answer:** **{ans}**\n\n"
                f"{E('inv_top', '🏆')} **Winner:** {interaction.user.mention} — `+{xp} XP`\n"
                f"Next question is ready below."
            )
            try:
                await interaction.response.edit_message(embed=emb, view=self)
            except Exception:
                pass
            self.winners_by_q.append(interaction.user.mention)
            await _award_xp(interaction.user, xp, self.channel)
        return _cb

    async def _next_cb(self, interaction: discord.Interaction):
        if interaction.user.bot:
            return
        if not self.solved:
            await interaction.response.send_message("Answer the current question first.", ephemeral=True)
            return
        self.index += 1
        if self.index >= len(self.questions):
            self.clear_items()
            emb = self._final_embed()
            try:
                await interaction.response.edit_message(embed=emb, view=self)
            except Exception:
                pass
            return
        self.current = self.questions[self.index]
        self._build_question()
        try:
            await interaction.response.edit_message(embed=self._question_embed(), view=self)
        except Exception:
            pass

    def _final_embed(self) -> discord.Embed:
        E = lambda n, d: _inv_emoji(self.guild, n, d)
        winners = self.winners_by_q or []
        lines = "\n".join(f"{i + 1}. {w}" for i, w in enumerate(winners)) if winners else "No winners this time."
        emb = discord.Embed(
            title=f"{E('al_party', '🎉')} 𝐓𝐑𝐈𝐕𝐈𝐀 𝐂𝐎𝐌𝐏𝐋𝐄𝐓𝐄",
            description=(
                f"**Questions Played:** `{len(self.questions)}`\n\n"
                f"{E('inv_top', '🏆')} **Round Winners**\n{lines}\n\n"
                f"Start a new quiz with `/trivia`."
            ),
            color=0xFACC15,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        emb.set_author(name="MCXSUPERX • Mini Games", icon_url=_ai_brand_icon())
        emb.set_footer(text=_clean_footer(self.guild, "Trivia • Thanks for playing"))
        return emb

    async def on_timeout(self):
        if self.message is not None:
            try:
                for item in self.children:
                    if isinstance(item, discord.ui.Button):
                        item.disabled = True
                await self.message.edit(view=self)
            except Exception:
                pass


@app_commands.command(name="trivia", description="AI trivia quiz — Minecraft, movies, anime and more! First correct answer wins XP.")
async def trivia_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This game can only be played inside a server.", ephemeral=True)
        return
    await interaction.response.defer()
    try:
        questions = await _ai_trivia_questions(5)
        if not questions:
            raise RuntimeError("No trivia questions generated")
        view = TriviaView(guild, interaction.channel, questions)
        view.message = await interaction.followup.send(embed=view._question_embed(), view=view, wait=True)
    except Exception as e:
        print(f"[!] trivia failed: {e}", flush=True)
        await interaction.followup.send(f"Could not start Trivia: {e}", ephemeral=True)


# ----- Games Hub (/games) -----
def _games_hub_embed(guild) -> discord.Embed:
    E = lambda n, d: _inv_emoji(guild, n, d)
    emb = discord.Embed(
        title=f"{E('mc_guess', '🎮')} 𝐌𝐂𝐗𝐒𝐔𝐏𝐄𝐑𝐗 𝐌𝐈𝐍𝐈 𝐆𝐀𝐌𝐄𝐒",
        description=(
            "> Pick a game from the buttons below and start playing.\n\n"
            f"{E('mc_guess', '⛏️')} **MC Guess** — AI-generated Minecraft riddle. First correct guess wins.\n"
            f"{E('a_verified', '✅')} **True or False** — 5 rapid-fire Minecraft facts. `+6 XP` per correct.\n"
            f"{E('al_sparkles', '⚡')} **Reaction Race** — Wait for **GO!** then react fastest.\n"
            f"{E('ttt_x', '❌')} **Tic-Tac-Toe** — Challenge a member or the AI. Winner gets `+30 XP`.\n"
            f"{E('mc_guess', '🔤')} **Unscramble** — Decode the scrambled word with A–Z letter icons. First correct wins.\n"
            f"{E('al_sparkles', '➕')} **Math Rush** — Solve the quick math before everyone else.\n"
            f"{E('mc_guess', '🎭')} **Guess the Mob** — Emoji riddles for Minecraft mobs. First correct wins.\n"
            f"{E('a_verified', '🧠')} **Trivia** — 5 questions on Minecraft, movies and anime.\n\n"
            f"{E('inv_active', '🔥')} **Games are open to everyone** — play as often as you like!"
        ),
        color=0x6366F1,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    emb.set_author(name="MCXSUPERX • Mini Games Hub", icon_url=_ai_brand_icon())
    emb.add_field(name="Games", value="`8 available`", inline=True)
    emb.add_field(name="Rewards", value="`XP on every win`", inline=True)
    emb.add_field(name="Cooldown", value="`None`", inline=True)
    emb.set_footer(text=_clean_footer(guild, "Choose a game below"))
    return emb

class TicTacToeOpponentSelect(discord.ui.UserSelect):
    def __init__(self, guild, host):
        super().__init__(placeholder="Choose an opponent...", min_values=1, max_values=1)
        self.guild = guild
        self.host = host

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.host.id:
            await interaction.response.send_message("Only the host can choose an opponent.", ephemeral=True)
            return
        opponent = self.values[0]
        if opponent.id == self.host.id:
            await interaction.response.send_message("You cannot challenge yourself — pick another member.", ephemeral=True)
            return
        view = TicTacToeView(self.guild, interaction.channel, self.host, opponent)
        if getattr(opponent, "bot", False):
            challenge_txt = (
                f"{self.host.mention} challenged **{opponent.display_name}** to Tic-Tac-Toe "
                f"{view.x_str} vs {view.o_str} — AI opponent"
            )
        else:
            challenge_txt = (
                f"{opponent.mention} — {self.host.mention} challenged you to Tic-Tac-Toe "
                f"{view.x_str} vs {view.o_str}"
            )
        await interaction.response.defer(ephemeral=True)
        try:
            msg = await interaction.channel.send(
                content=challenge_txt,
                embed=view._embed(),
                view=view,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
            view.message = msg
            await interaction.followup.send("✅ Tic-Tac-Toe match started below!", ephemeral=True)
        except Exception as e:
            print(f"[!] tictactoe chooser start failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start the match: {e}", ephemeral=True)


class TicTacToeChooserView(discord.ui.View):
    def __init__(self, guild, host):
        super().__init__(timeout=120)
        self.guild = guild
        self.host = host
        self.add_item(TicTacToeOpponentSelect(guild, host))
        ai_btn = discord.ui.Button(label="Play vs AI", style=discord.ButtonStyle.success)
        em = _inv_partial(guild, "mc_guess") or _inv_partial(guild, "ttt_o")
        if em is not None:
            ai_btn.emoji = em
        ai_btn.callback = self._play_ai
        self.add_item(ai_btn)

    async def _play_ai(self, interaction: discord.Interaction):
        if interaction.user.id != self.host.id:
            await interaction.response.send_message("Only the host can start this match.", ephemeral=True)
            return
        bot_member = self.guild.me
        if bot_member is None:
            await interaction.response.send_message("Could not find the bot member.", ephemeral=True)
            return
        view = TicTacToeView(self.guild, interaction.channel, self.host, bot_member)
        challenge_txt = (
            f"{self.host.mention} challenged **{bot_member.display_name}** to Tic-Tac-Toe "
            f"{view.x_str} vs {view.o_str} — AI opponent"
        )
        await interaction.response.defer(ephemeral=True)
        try:
            msg = await interaction.channel.send(
                content=challenge_txt,
                embed=view._embed(),
                view=view,
                allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False),
            )
            view.message = msg
            await interaction.followup.send("✅ Tic-Tac-Toe match started below!", ephemeral=True)
        except Exception as e:
            print(f"[!] tictactoe AI start failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start the match: {e}", ephemeral=True)


class GamesHubView(discord.ui.View):
    def __init__(self, guild):
        super().__init__(timeout=300)
        self.guild = guild
        self.message = None
        self._add_buttons()

    def _btn(self, label, style, emoji_name, fallback_emoji, callback):
        btn = discord.ui.Button(label=label, style=style)
        em = _inv_partial(self.guild, emoji_name)
        if em is not None:
            btn.emoji = em
        else:
            btn.emoji = fallback_emoji
        btn.callback = callback
        return btn

    def _add_buttons(self):
        b = lambda label, style, ename, fb, cb: self._btn(label, style, ename, fb, cb)
        self.add_item(b("MC Guess", discord.ButtonStyle.primary, "mc_guess", "⛏️", self._mcguess))
        self.add_item(b("True or False", discord.ButtonStyle.primary, "a_verified", "✅", self._truefalse))
        self.add_item(b("Reaction Race", discord.ButtonStyle.primary, "al_sparkles", "⚡", self._reaction))
        self.add_item(b("Tic-Tac-Toe", discord.ButtonStyle.primary, "ttt_x", "❌", self._tictactoe))
        self.add_item(b("Unscramble", discord.ButtonStyle.primary, "mc_guess", "🔤", self._unscramble))
        self.add_item(b("Math Rush", discord.ButtonStyle.primary, "al_sparkles", "➕", self._mathrush))
        self.add_item(b("Guess the Mob", discord.ButtonStyle.primary, "mc_guess", "🎭", self._guessmob))
        self.add_item(b("Trivia", discord.ButtonStyle.primary, "a_verified", "🧠", self._trivia))
        self.add_item(b("My XP", discord.ButtonStyle.secondary, "inv_active", "🔥", self._my_xp))
        self.add_item(b("XP Leaderboard", discord.ButtonStyle.secondary, "inv_top", "🏆", self._xplb))

    async def _unscramble(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            answer, hint, category = await _ai_unscramble_data()
            view = UnscrambleView(self.guild, interaction.channel, answer, _shuffle_word(answer), hint, category, time.time())
            msg = await interaction.followup.send(embed=view._embed(), view=view, wait=True)
            view.message = msg
        except Exception as e:
            print(f"[!] hub unscramble failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start Unscramble: {e}", ephemeral=True)

    async def _mathrush(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            q, ans, wrong = await _ai_math_data()
            options = [ans] + list(wrong)
            random.shuffle(options)
            view = MathRushView(self.guild, interaction.channel, q, ans, options, time.time())
            msg = await interaction.followup.send(embed=view._embed(), view=view, wait=True)
            view.message = msg
        except Exception as e:
            print(f"[!] hub mathrush failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start Math Rush: {e}", ephemeral=True)

    async def _guessmob(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            emojis, answer, hint, category, wrong = await _ai_guessmob_data()
            options = [answer] + list(wrong)
            random.shuffle(options)
            view = GuessMobView(self.guild, interaction.channel, emojis, answer, hint, category, options, time.time())
            msg = await interaction.followup.send(embed=view._embed(), view=view, wait=True)
            view.message = msg
        except Exception as e:
            print(f"[!] hub guessmob failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start Guess the Mob: {e}", ephemeral=True)

    async def _trivia(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            questions = await _ai_trivia_questions(5)
            if not questions:
                raise RuntimeError("No trivia questions generated")
            view = TriviaView(self.guild, interaction.channel, questions)
            msg = await interaction.followup.send(embed=view._question_embed(), view=view, wait=True)
            view.message = msg
        except Exception as e:
            print(f"[!] hub trivia failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start Trivia: {e}", ephemeral=True)

    async def _mcguess(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            answer, hint_desc, category, hint_emoji, wrong = await _ai_mcguess_question()
            options = [answer] + list(wrong)
            random.shuffle(options)
            view = MCGuessView(self.guild, answer, options, hint_emoji, hint_desc, category, time.time(), interaction.channel)
            msg = await interaction.followup.send(embed=view._question_embed(), view=view, wait=True)
            view.message = msg
        except Exception as e:
            print(f"[!] hub mcguess failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start MC Guess: {e}", ephemeral=True)

    async def _truefalse(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            user = interaction.user if isinstance(interaction.user, discord.Member) else self.guild.get_member(interaction.user.id)
            if user is None:
                await interaction.followup.send("Could not find your member profile.", ephemeral=True)
                return
            questions = random.sample(MC_TRUE_FALSE, k=min(5, len(MC_TRUE_FALSE)))
            view = MCTrueFalseView(self.guild, interaction.channel, user, questions)
            msg = await interaction.followup.send(embed=view._question_embed(), view=view, wait=True)
            view.message = msg
        except Exception as e:
            print(f"[!] hub truefalse failed: {e}", flush=True)
            await interaction.followup.send(f"Could not start True or False: {e}", ephemeral=True)

    async def _reaction(self, interaction: discord.Interaction):
        try:
            view = ReactionRaceView(self.guild, interaction.channel, interaction.user)
            await interaction.response.send_message(embed=view._base_embed("wait"), view=view)
            view.message = await interaction.original_response()
            view.start_task = asyncio.create_task(view.begin())
        except Exception as e:
            print(f"[!] hub reactionrace failed: {e}", flush=True)
            if interaction.response.is_done():
                await interaction.followup.send(f"Could not start Reaction Race: {e}", ephemeral=True)
            else:
                await interaction.response.send_message(f"Could not start Reaction Race: {e}", ephemeral=True)

    async def _tictactoe(self, interaction: discord.Interaction):
        host = interaction.user if isinstance(interaction.user, discord.Member) else self.guild.get_member(interaction.user.id)
        if host is None:
            await interaction.response.send_message("Could not find your member profile.", ephemeral=True)
            return
        emb = discord.Embed(
            title="❌ 𝐓𝐈𝐂 𝐓𝐀𝐂 𝐓𝐎𝐄 ⭕",
            description="Choose an **opponent** from the dropdown below, or play against the **AI**.",
            color=0x8B5CF6,
        )
        emb.set_footer(text=_clean_footer(self.guild, "Tic-Tac-Toe • Choose opponent"))
        await interaction.response.send_message(
            embed=emb, view=TicTacToeChooserView(self.guild, host), ephemeral=True
        )

    async def _my_xp(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            member = interaction.user if isinstance(interaction.user, discord.Member) else self.guild.get_member(interaction.user.id)
            if member is None:
                await interaction.followup.send("Could not find your member profile.", ephemeral=True)
                return
            uid = str(member.id)
            stats = _level_user_stats(uid)
            lvl, xp_in, need = _level_from_xp(stats["xp"])
            rank, total = _level_rank(self.guild, uid)
            bar, pct = _xp_progress_bar(xp_in, need, 14)
            E = lambda n, d: _inv_emoji(self.guild, n, d)
            avatar_bytes = await _fetch_avatar_bytes(member.display_avatar.url)
            card = await asyncio.to_thread(
                _build_rank_card, member.display_name, avatar_bytes, lvl, xp_in, need,
                rank, total, stats["messages"],
            )
            file = discord.File(card, filename="rank.png")
            emb = discord.Embed(
                title=f"{E('inv_top', '🏆')} 𝐗𝐏 𝐏𝐑𝐎𝐅𝐈𝐋𝐄",
                description=(
                    f"**{member.mention}**\n\n"
                    f"{E('inv_active', '🔥')} **Level** `{lvl}`  •  **Rank** `#{rank}` / `{total}`\n"
                    f"✨ **Total XP** `{stats['xp']:,}`  •  **Messages** `{stats['messages']:,}`\n"
                    f"`{bar}` **{pct}%** — `{xp_in:,}/{need:,}` XP to Level {lvl + 1}"
                ),
                color=0x2F7CF6,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • XP System", icon_url=member.display_avatar.url)
            emb.set_image(url="attachment://rank.png")
            emb.set_footer(text=_clean_footer(self.guild, f"Requested by {interaction.user.display_name}"))
            await interaction.followup.send(embed=emb, file=file)
        except Exception as e:
            print(f"[!] hub xp failed: {e}", flush=True)
            await interaction.followup.send(f"Could not load your XP profile: {e}", ephemeral=True)

    async def _xplb(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            caller = interaction.user if isinstance(interaction.user, discord.Member) else self.guild.get_member(interaction.user.id)
            await interaction.followup.send(embed=_xplb_embed(self.guild, caller))
        except Exception as e:
            print(f"[!] hub xplb failed: {e}", flush=True)
            await interaction.followup.send(f"Could not load the XP leaderboard: {e}", ephemeral=True)

    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass


@app_commands.command(name="games", description="Mini games hub — play MC Guess, True/False, Reaction Race, Tic-Tac-Toe and more")
async def games_cmd(interaction: discord.Interaction):
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message("This command can only be used inside a server.", ephemeral=True)
        return
    try:
        view = GamesHubView(guild)
        await interaction.response.send_message(embed=_games_hub_embed(guild), view=view)
        view.message = await interaction.original_response()
    except Exception as e:
        print(f"[!] games hub failed: {e}", flush=True)



async def ai_start_game(guild, channel, actor, game: str, opponent=None) -> dict:
    """Start a mini-game programmatically (used by the AI Agent start_game tool)."""
    if guild is None or channel is None:
        raise ValueError("A server text channel is required to start a game")
    raw = re.sub(r"[^a-z0-9]", "", str(game or "").lower())
    aliases = {
        "mcguess": "mcguess", "guess": "mcguess", "minecraftguess": "mcguess", "mcguessgame": "mcguess",
        "truefalse": "truefalse", "trueorfalse": "truefalse", "tf": "truefalse", "truefalsegame": "truefalse",
        "reactionrace": "reactionrace", "reaction": "reactionrace", "react": "reactionrace",
        "tictactoe": "tictactoe", "ttt": "tictactoe",
        "unscramble": "unscramble", "scramble": "unscramble", "wordscramble": "unscramble",
        "mathrush": "mathrush", "math": "mathrush", "mathgame": "mathrush",
        "guessmob": "guessmob", "guessthemob": "guessmob", "emojiriddle": "guessmob",
        "trivia": "trivia", "quiz": "trivia", "triviagame": "trivia",
        "games": "games", "gameshub": "games", "hub": "games", "listgames": "games",
    }
    key = aliases.get(raw)
    if not key:
        raise ValueError("Unknown game. Use: mcguess, unscramble, mathrush, guessmob, trivia, truefalse, reactionrace, tictactoe, games")
    host = actor if isinstance(actor, discord.Member) else guild.get_member(getattr(actor, "id", 0) or 0)
    if host is None:
        host = actor
    allowed = discord.AllowedMentions(everyone=False, roles=False, users=True)

    if key == "games":
        view = GamesHubView(guild)
        msg = await channel.send(embed=_games_hub_embed(guild), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "Games Hub", "message_id": str(msg.id)}

    if key == "mcguess":
        answer, hint_desc, category, hint_emoji, wrong = await _ai_mcguess_question()
        options = [answer] + list(wrong)
        random.shuffle(options)
        view = MCGuessView(guild, answer, options, hint_emoji, hint_desc, category, time.time(), channel)
        msg = await channel.send(embed=view._question_embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "MC Guess", "message_id": str(msg.id)}

    if key == "truefalse":
        user = host if isinstance(host, discord.Member) else guild.get_member(getattr(host, "id", 0) or 0)
        if user is None:
            raise ValueError("Could not find your member profile for True or False")
        questions = random.sample(MC_TRUE_FALSE, k=min(5, len(MC_TRUE_FALSE)))
        view = MCTrueFalseView(guild, channel, user, questions)
        msg = await channel.send(embed=view._question_embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "True or False", "message_id": str(msg.id)}

    if key == "reactionrace":
        view = ReactionRaceView(guild, channel, host)
        msg = await channel.send(embed=view._base_embed("wait"), view=view, allowed_mentions=allowed)
        view.message = msg
        view.start_task = asyncio.create_task(view.begin())
        return {"game": "Reaction Race", "message_id": str(msg.id)}

    if key == "tictactoe":
        player_x = host if isinstance(host, discord.Member) else guild.get_member(getattr(host, "id", 0) or 0)
        if player_x is None:
            raise ValueError("Could not find your member profile for Tic-Tac-Toe")
        player_o = opponent or guild.me
        if player_o is None:
            raise ValueError("Opponent not found")
        view = TicTacToeView(guild, channel, player_x, player_o)
        if getattr(player_o, "bot", False):
            challenge_txt = (
                f"{player_x.mention} challenged **{player_o.display_name}** to Tic-Tac-Toe "
                f"{view.x_str} vs {view.o_str} — AI opponent"
            )
            label = "Tic-Tac-Toe vs AI"
        else:
            challenge_txt = (
                f"{player_o.mention} — {player_x.mention} challenged you to Tic-Tac-Toe "
                f"{view.x_str} vs {view.o_str}"
            )
            label = f"Tic-Tac-Toe vs {player_o.display_name}"
        msg = await channel.send(content=challenge_txt, embed=view._embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": label, "message_id": str(msg.id)}

    if key == "unscramble":
        answer, hint, category = await _ai_unscramble_data()
        view = UnscrambleView(guild, channel, answer, _shuffle_word(answer), hint, category, time.time())
        msg = await channel.send(embed=view._embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "Unscramble", "message_id": str(msg.id)}

    if key == "mathrush":
        q, ans, wrong = await _ai_math_data()
        options = [ans] + list(wrong)
        random.shuffle(options)
        view = MathRushView(guild, channel, q, ans, options, time.time())
        msg = await channel.send(embed=view._embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "Math Rush", "message_id": str(msg.id)}

    if key == "guessmob":
        emojis, answer, hint, category, wrong = await _ai_guessmob_data()
        options = [answer] + list(wrong)
        random.shuffle(options)
        view = GuessMobView(guild, channel, emojis, answer, hint, category, options, time.time())
        msg = await channel.send(embed=view._embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "Guess the Mob", "message_id": str(msg.id)}

    if key == "trivia":
        questions = await _ai_trivia_questions(5)
        if not questions:
            raise RuntimeError("No trivia questions generated")
        view = TriviaView(guild, channel, questions)
        msg = await channel.send(embed=view._question_embed(), view=view, allowed_mentions=allowed)
        view.message = msg
        return {"game": "Trivia", "message_id": str(msg.id)}

    raise ValueError("Unknown game")

def create_bot(privileged: bool):
    global LIMITED
    LIMITED = not privileged
    intents = discord.Intents.default()
    if privileged:
        intents.message_content = True
        intents.members = True
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    music = MusicPlayer(client, STATE, save_state)
    music.guild_id = GUILD_ID

    emoji_group = EmojiGroup()
    emoji_group.add_command(AddGroup())
    tree.add_command(emoji_group)
    tree.add_command(AutoModGroup())
    tree.add_command(RolesGroup())
    tree.add_command(InviteGroup())
    tree.add_command(MinecraftGroup())
    tree.add_command(ModGroup())
    tree.add_command(GiveawayGroup())
    tree.add_command(TicketGroup())
    tree.add_command(mcguess_cmd)
    tree.add_command(truefalse_cmd)
    tree.add_command(reactionrace_cmd)
    tree.add_command(tictactoe_cmd)
    tree.add_command(SlowmodeGroup())
    tree.add_command(games_cmd)
    tree.add_command(unscramble_cmd)
    tree.add_command(mathrush_cmd)
    tree.add_command(guessmob_cmd)
    tree.add_command(trivia_cmd)
    register_music_commands(tree, music)

    @tree.command(name="xp", description="Show a member's XP, level and rank")
    @app_commands.describe(user="Member whose XP to view (optional)")
    async def xp_command(interaction: discord.Interaction, user: discord.Member = None):
        await interaction.response.defer()
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("This command can only be used inside a server.", ephemeral=True)
            return
        member = user or (interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id))
        if member is None:
            await interaction.followup.send("Could not find this member.", ephemeral=True)
            return
        uid = str(member.id)
        stats = _level_user_stats(uid)
        lvl, xp_in, need = _level_from_xp(stats["xp"])
        rank, total = _level_rank(guild, uid)
        bar, pct = _xp_progress_bar(xp_in, need, 14)
        E = lambda n, d: _inv_emoji(guild, n, d)
        avatar_bytes = await _fetch_avatar_bytes(member.display_avatar.url)
        try:
            card = await asyncio.to_thread(
                _build_rank_card, member.display_name, avatar_bytes, lvl, xp_in, need,
                rank, total, stats["messages"],
            )
            file = discord.File(card, filename="rank.png")
            emb = discord.Embed(
                title=f"{E('inv_top', '🏆')} 𝐗𝐏 𝐏𝐑𝐎𝐅𝐈𝐋𝐄",
                description=(
                    f"**{member.mention}**\n\n"
                    f"{E('inv_active', '🔥')} **Level** `{lvl}`  •  **Rank** `#{rank}` / `{total}`\n"
                    f"✨ **Total XP** `{stats['xp']:,}`  •  **Messages** `{stats['messages']:,}`\n"
                    f"`{bar}` **{pct}%** — `{xp_in:,}/{need:,}` XP to Level {lvl + 1}"
                ),
                color=0x2F7CF6,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • XP System", icon_url=member.display_avatar.url)
            emb.set_image(url="attachment://rank.png")
            emb.set_footer(text=_clean_footer(guild, f"Requested by {interaction.user.display_name}"))
            await interaction.followup.send(embed=emb, file=file)
        except Exception as e:
            print(f"[!] xp card failed: {e}", flush=True)
            emb = discord.Embed(
                title=f"{E('inv_top', '🏆')} 𝐗𝐏 𝐏𝐑𝐎𝐅𝐈𝐋𝐄",
                description=(
                    f"**{member.mention}**\n\n"
                    f"🔥 **Level** `{lvl}`  •  **Rank** `#{rank}` / `{total}`\n"
                    f"✨ **Total XP** `{stats['xp']:,}`\n"
                    f"`{bar}` **{pct}%** — `{xp_in:,}/{need:,}` XP to Level {lvl + 1}"
                ),
                color=0x2F7CF6,
            )
            emb.set_thumbnail(url=member.display_avatar.url)
            emb.set_footer(text=_clean_footer(guild, "XP System"))
            await interaction.followup.send(embed=emb)

    @tree.command(name="xplb", description="Top 10 XP leaderboard with your own rank")
    async def xplb_command(interaction: discord.Interaction):
        await interaction.response.defer()
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("This command can only be used inside a server.", ephemeral=True)
            return
        caller = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        try:
            emb = _xplb_embed(guild, caller)
            await interaction.followup.send(embed=emb)
        except Exception as e:
            print(f"[!] xplb failed: {e}", flush=True)
            await interaction.followup.send(f"Could not load the XP leaderboard: {e}", ephemeral=True)

    @tree.command(name="rank", description="View a member's XP rank card")
    @app_commands.describe(user="Member whose rank to view (optional)")
    async def rank_command(interaction: discord.Interaction, user: discord.Member = None):
        await interaction.response.defer()
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("This command can only be used inside a server.", ephemeral=True)
            return
        member = user or (interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id))
        if member is None:
            await interaction.followup.send("Could not find this member.", ephemeral=True)
            return
        uid = str(member.id)
        stats = _level_user_stats(uid)
        lvl, xp_in, need = _level_from_xp(stats["xp"])
        rank, total = _level_rank(guild, uid)
        avatar_bytes = await _fetch_avatar_bytes(member.display_avatar.url)
        try:
            card = await asyncio.to_thread(
                _build_rank_card, member.display_name, avatar_bytes, lvl, xp_in, need,
                rank, total, stats["messages"],
            )
            file = discord.File(card, filename="rank.png")
            emb = discord.Embed(
                description=(
                    f"{_inv_emoji(guild, 'inv_active', '🔥')} **{member.mention}** — Level **{lvl}** • Rank **#{rank}**/{total}\n"
                    f"`{stats['xp']:,}` total XP • `{xp_in:,}/{need:,}` next level"
                ),
                color=0x2F7CF6,
                timestamp=datetime.datetime.now(datetime.timezone.utc),
            )
            emb.set_author(name="MCXSUPERX • XP Rank Card", icon_url=member.display_avatar.url)
            emb.set_image(url="attachment://rank.png")
            emb.set_footer(text=_clean_footer(guild, "XP System"))
            await interaction.followup.send(embed=emb, file=file)
        except Exception as e:
            print(f"[!] rank card failed: {e}", flush=True)
            emb = discord.Embed(
                title="𝐗𝐏 𝐑𝐀𝐍𝐊",
                description=f"{member.mention} — Level **{lvl}** • Rank **#{rank}**/{total}\n`{stats['xp']:,}` total XP",
                color=0x2F7CF6,
            )
            emb.set_thumbnail(url=member.display_avatar.url)
            emb.set_footer(text=_clean_footer(guild, "XP System"))
            await interaction.followup.send(embed=emb)

    @tree.command(name="userinfo", description="User ki full info dekho — roles, invites, level, warnings")
    @app_commands.describe(user="Kis user ki info dekhni hai (optional)")
    async def userinfo_command(interaction: discord.Interaction, user: discord.Member = None):
        await interaction.response.defer()
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        member = user or (interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id))
        if member is None:
            await interaction.followup.send("User nahi mila.", ephemeral=True)
            return
        await interaction.followup.send(embed=_userinfo_embed(guild, member))

    @tree.command(name="serverinfo", description="Server ki full info dekho")
    async def serverinfo_command(interaction: discord.Interaction):
        await interaction.response.defer()
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.", ephemeral=True)
            return
        await interaction.followup.send(embed=_serverinfo_embed(guild))

    @tree.command(name="ai", description="Ask McxBot AI (staff = agentic actions). Attach image/GIF for vision analysis.")
    async def ai_command(interaction: discord.Interaction, prompt: str, private: bool = False,
                         file: discord.Attachment = None):
        await interaction.response.defer(ephemeral=bool(private), thinking=True)
        if not ai_configured():
            await interaction.followup.send(embed=_ai_error_embed("NVIDIA_API_KEY is not configured"), ephemeral=True)
            return
        if interaction.guild is None:
            await interaction.followup.send(embed=_ai_error_embed("Use this command inside the MCXSUPERX server."), ephemeral=True)
            return
        key = (interaction.channel_id, interaction.user.id)
        attachments = [file] if file is not None else None
        try:
            reply, actions, agent_mode = await _run_ai_for(
                client, interaction.guild, interaction.channel, interaction.user,
                prompt, history_key=key, attachments=attachments,
            )
            embed = _ai_result_embed(reply, actions, agent_mode)
            await interaction.followup.send(embed=embed, ephemeral=bool(private))
        except Exception as e:
            print(f"[!] /ai failed: {e}", flush=True)
            await interaction.followup.send(embed=_ai_error_embed(str(e)), ephemeral=True)

    @tree.command(name="new-video", description="Test: post the latest YouTube video notification now (staff only)")
    async def new_video_command(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if interaction.guild is None:
            await interaction.followup.send(embed=_ai_error_embed("Use this inside the MCXSUPERX server."), ephemeral=True)
            return
        member = interaction.user if isinstance(interaction.user, discord.Member) else interaction.guild.get_member(interaction.user.id)
        if not _is_ai_staff(member):
            await interaction.followup.send(embed=_ai_error_embed("Only staff/owner can test the video notifier."), ephemeral=True)
            return
        channel = _find_new_videos_channel(interaction.guild)
        if channel is None:
            await interaction.followup.send(embed=_ai_error_embed("New Videos channel nahi mila. `NEW_VIDEO_CHANNEL_ID` env set karo."), ephemeral=True)
            return
        try:
            video = None
            for src in _yt_sources():
                cid = await _resolve_yt_source(src)
                if not cid:
                    continue
                videos = await _fetch_yt_feed(cid)
                if videos:
                    video = videos[0]
                    break
            if not video:
                await interaction.followup.send(embed=_ai_error_embed("YouTube se latest video fetch nahi hua. Thodi der baad try karo."), ephemeral=True)
                return
            await _send_yt_notification(interaction.guild, channel, video)
            embed = discord.Embed(
                title="✅ Test Notification Sent",
                description=f"**Latest video:** [{video.get('title')}]({video.get('url')})\n📍 Posted in {channel.mention}",
                color=0x22C55E,
            )
            embed.set_footer(text="McxBot AI • Powered By RockSky1")
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            print(f"[!] /new-video failed: {e}", flush=True)
            await interaction.followup.send(embed=_ai_error_embed(str(e)), ephemeral=True)

    @tree.command(name="ping", description="Check MCX BOT latency and live status")
    async def ping_command(interaction: discord.Interaction):
        latency = round((client.latency or 0) * 1000)
        uptime = int(time.time() - _AI_STARTED_AT)
        h, rem = divmod(uptime, 3600)
        m, sec = divmod(rem, 60)
        g = interaction.guild or client.get_guild(GUILD_ID)
        emojis = {e.name: f"<{'a' if e.animated else ''}:{e.name}:{e.id}>" for e in (g.emojis if g else [])}
        check = emojis.get("a_verified", "✅")
        bolt = emojis.get("a_bolt", "⚡")
        ai_txt = "ON" if ai_configured() else "OFF"
        embed = discord.Embed(
            title="🏓 PONG!",
            description=(
                f"{bolt} **Latency:** `{latency} ms`\n"
                f"🟢 **Status:** Online {check}\n"
                f"🤖 **AI:** {ai_txt}\n"
                f"🛡️ **AutoMod:** {'ON' if STATE.get('enabled', True) else 'OFF'}\n"
                f"⏱️ **Uptime:** `{h}h {m}m {sec}s`\n"
                f"🚀 **Boosts:** `{g.premium_subscription_count if g else 0}` (Level {g.premium_tier if g else 0})"
            ),
            color=0x2F7CF6,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_footer(text="McxBot AI • Powered By RockSky1")
        await interaction.response.send_message(embed=embed)

    @tree.error
    async def _tree_error(interaction: discord.Interaction, error):
        try:
            import traceback
            traceback.print_exception(type(error), error, error.__traceback__)
            msg = f"❌ Command error: {str(error)[:300]}"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            pass

    @client.event
    async def on_ready():
        global _BOT_AVATAR_URL
        try:
            if client.user and client.user.display_avatar:
                _BOT_AVATAR_URL = client.user.display_avatar.url
        except Exception:
            pass
        guild_obj = discord.Object(id=GUILD_ID)
        try:
            tree.copy_global_to(guild=guild_obj)
            synced = await tree.sync(guild=guild_obj)
            print(f"[+] Logged in as {client.user} | synced {len(synced)} top-level command(s)", flush=True)
        except Exception as e:
            print(f"[!] Command sync failed: {e}", flush=True)
        g0 = client.get_guild(GUILD_ID)
        for make_view in (
            lambda: TicketPanelView(g0),
            lambda: TicketControlView(g0),
        ):
            try:
                client.add_view(make_view())
            except Exception as e:
                print(f"[!] persistent view register failed: {e}", flush=True)
        try:
            for gid, gv in _gv_root().items():
                if not gv.get("ended"):
                    try:
                        view = GiveawayEnterView(gid, g0)
                        _gv_runtime_views[gid] = view
                        client.add_view(view)
                    except Exception as e:
                        print(f"[!] giveaway view register failed {gid}: {e}", flush=True)
        except Exception as e:
            print(f"[!] persistent views register failed: {e}", flush=True)
        try:
            await client.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    name="Over McxSuper Server",
                ),
                status=discord.Status.online,
            )
        except Exception:
            pass
        print(f"[+] AI: {'ON (' + ai_model_name() + ')' if ai_configured() else 'OFF (NVIDIA_API_KEY missing)'}", flush=True)
        await _restore_state_from_discord(client)
        await _startup_sync(client)
        try:
            asyncio.create_task(music.on_ready())
        except Exception as e:
            print(f"[!] music startup failed: {e}", flush=True)

    @client.event
    async def on_wavelink_node_ready(payload):
        try:
            await music.handle_node_ready(payload)
        except Exception as e:
            print(f"[!] wavelink node ready handler error: {e}", flush=True)

    @client.event
    async def on_wavelink_node_disconnected(payload):
        try:
            node = getattr(payload, "node", None)
            print(f"[!] Lavalink node disconnected: {getattr(node, 'identifier', node)}", flush=True)
        except Exception:
            pass

    @client.event
    async def on_wavelink_track_start(payload):
        try:
            await music.handle_track_start(payload)
        except Exception as e:
            print(f"[!] wavelink track start handler error: {e}", flush=True)

    @client.event
    async def on_wavelink_track_end(payload):
        try:
            await music.handle_track_end(payload)
        except Exception as e:
            print(f"[!] wavelink track end handler error: {e}", flush=True)

    @client.event
    async def on_wavelink_track_exception(payload):
        try:
            player = getattr(payload, "player", None)
            guild = getattr(player, "guild", None)
            if guild is not None:
                await music.refresh_panel(guild, create_if_missing=False)
        except Exception:
            pass

    @client.event
    async def on_wavelink_inactive_player(player):
        try:
            await music.handle_inactive(player)
        except Exception:
            pass

    async def _startup_sync(client):
        asyncio.create_task(_ai_chat_scanner(client))
        asyncio.create_task(_yt_video_notifier(client))
        asyncio.create_task(_giveaway_loop(client))
        asyncio.create_task(_state_backup_loop(client))
        async def _inv_init():
            await client.wait_until_ready()
            await asyncio.sleep(4)
            g = client.get_guild(GUILD_ID)
            if g:
                await _invite_snapshot(g, reconcile=True)
                print("[+] Invite tracker: cache synced", flush=True)
        asyncio.create_task(_inv_init())
        async def _inv_refresh_loop():
            await client.wait_until_ready()
            while not client.is_closed():
                await asyncio.sleep(60)
                try:
                    g = client.get_guild(GUILD_ID)
                    if g:
                        await _invite_snapshot(g)
                except Exception as e:
                    print(f"[!] invite refresh error: {e}", flush=True)
        asyncio.create_task(_inv_refresh_loop())
        if LIMITED:
            print("[!] LIMITED MODE: privileged intents OFF -> using REST message polling AutoMod.", flush=True)
            print("    (Auto role sync on join still needs Server Members intent in Developer Portal.)", flush=True)
            poller = RestAutoModPoller()
            client._automod_poller = poller
            asyncio.create_task(poller.run(_api, GUILD_ID))
            asyncio.create_task(_member_count_loop(_api, GUILD_ID))
            print("[+] AutoMod: ON (REST polling mode, 3s interval)", flush=True)
            print("[+] Member count updater: ON (45s interval)", flush=True)
        else:
            g = client.get_guild(GUILD_ID)
            if g:
                try:
                    added = await sync_member_roles(g)
                    print(f"[+] Auto Role Sync on startup: added Member role to {added} members", flush=True)
                except Exception as e:
                    print(f"[!] startup role sync failed: {e}", flush=True)
            if g:
                role = _booster_role(g)
                if role:
                    for m in getattr(g, "premium_subscribers", []):
                        if role not in m.roles:
                            try:
                                await m.add_roles(role, reason="Existing booster sync")
                            except Exception:
                                pass
            asyncio.create_task(_member_count_loop(_api, GUILD_ID))
            print(f"[+] AutoMod: {'ON' if STATE.get('enabled', True) else 'OFF'} (default ON, full monitoring active)", flush=True)
            print("[+] Member count updater: ON", flush=True)

    async def _limited_role_sync_loop():
        while LIMITED:
            await asyncio.sleep(300)
            try:
                added = await asyncio.to_thread(rest_sync_member_roles)
                if added > 0:
                    print(f"[+] Periodic role sync: added Member role to {added} members", flush=True)
            except Exception as e:
                print(f"[!] periodic role sync error: {e}", flush=True)

    if privileged:
        @client.event
        async def on_message(message: discord.Message):
            if message.author.bot:
                return
            if message.guild is None:
                await _handle_ai_dm(message, client)
                return
            if message.guild.id != GUILD_ID:
                return
            if await _handle_ticket_message(message, client):
                return
            try:
                if await _handle_invite_promo(message):
                    return
            except Exception as e:
                print(f"[!] invite guard error: {e}", flush=True)
            # Abuse / AI mention spam protection must run before AI reply so abusers get timed out.
            if STATE.get("enabled", True):
                author_m = message.author if isinstance(message.author, discord.Member) else message.guild.get_member(message.author.id)
                if author_m is not None and not _is_staff(author_m) and not _is_ai_staff(author_m):
                    try:
                        if _is_duplicate_spam(message):
                            _dup_times[message.author.id].clear()
                            await _apply_violation(message, "Copy-paste spam (same message repeated)")
                            return
                    except Exception as e:
                        print(f"[!] duplicate spam check error: {e}", flush=True)
                    hit = _abuse_hit(message.content or "")
                    mentions_bot = bool(client.user and (client.user in message.mentions or _is_reply_to_bot(message, client)))
                    if hit:
                        matched, severity = hit
                        base = "Severe abusive language" if severity == "high" else "Abusive language"
                        label = f"{base} towards AI" if mentions_bot else base
                        await _apply_violation(message, label, severity=severity)
                        return
            try:
                if await music.handle_message(message):
                    return
            except Exception as e:
                print(f"[!] music message handler error: {e}", flush=True)
            if _asks_about_mcx(message, message.guild):
                await _handle_mcx_identity_question(message)
                return
            if client.user and (client.user in message.mentions or _is_reply_to_bot(message, client)):
                await _handle_ai_mention(message, client)
                return
            if not STATE.get("enabled", True):
                return
            now = time.time()
            dq = _message_times[message.author.id]
            dq.append(now)
            while dq and now - dq[0] > FLOOD_WINDOW:
                dq.popleft()
            if len(dq) >= FLOOD_LIMIT:
                dq.clear()
                await _apply_violation(message, "Spam / flood (बहुत जल्दी messages)")
                return
            hit = _abuse_hit(message.content or "")
            if hit:
                _matched, severity = hit
                await _apply_violation(
                    message,
                    "Severe abusive language" if severity == "high" else "Abusive language",
                    severity=severity,
                )
                return
            try:
                await _handle_level_message(message)
            except Exception as e:
                print(f"[!] level handler error: {e}", flush=True)

        @client.event
        async def on_member_join(member: discord.Member):
            if member.guild.id != GUILD_ID:
                return
            if member.bot:
                return
            try:
                await _track_invite_join(member)
            except Exception as e:
                print(f"[!] invite join track error: {e}", flush=True)
            role = _member_role(member.guild)
            if role and role not in member.roles:
                try:
                    await member.add_roles(role, reason="Auto Role Sync: Member")
                except Exception as e:
                    print(f"[!] auto-role failed for {member}: {e}", flush=True)
            # rich MineBots-style welcome message
            try:
                ch = _find_channel(member.guild, ["ᴡᴇʟᴄᴏᴍᴇ", "welcome", "👋"])
                if ch:
                    embed, file = _welcome_payload(member.guild, member)
                    content = f"✨ Welcome {member.mention} 🎉!"
                    if file is not None:
                        await ch.send(content=content, embed=embed, file=file)
                    else:
                        await ch.send(content=content, embed=embed)
            except Exception as e:
                print(f"[!] welcome message failed: {e}", flush=True)
            # DM the new member too
            try:
                dm_embed, dm_file = _welcome_payload(member.guild, member)
                dm_content = f"👋 **Welcome to MCXSUPERX, {member.name}!** 🎉"
                if dm_file is not None:
                    await member.send(content=dm_content, embed=dm_embed, file=dm_file)
                else:
                    await member.send(content=dm_content, embed=dm_embed)
                print(f"[+] Welcome DM sent to {member}", flush=True)
            except Exception as e:
                print(f"[!] welcome DM skipped for {member}: {e}", flush=True)
            try:
                await _update_member_count(_api, str(GUILD_ID))
            except Exception:
                pass

        @client.event
        async def on_member_remove(member: discord.Member):
            if member.guild.id != GUILD_ID or member.bot:
                return
            try:
                _track_invite_leave(member)
            except Exception as e:
                print(f"[!] invite leave track error: {e}", flush=True)

        @client.event
        async def on_member_update(before: discord.Member, after: discord.Member):
            if after.guild.id != GUILD_ID or after.bot:
                return
            was_boosting = before.premium_since is not None
            is_boosting = after.premium_since is not None
            if is_boosting and not was_boosting:
                await _handle_boost(after.guild, after)
            elif was_boosting and not is_boosting:
                role = _booster_role(after.guild)
                if role and role in after.roles:
                    try:
                        await after.remove_roles(role, reason="Boost expired")
                    except Exception as e:
                        print(f"[!] booster role remove failed: {e}", flush=True)

    return client


def _intents_flags() -> tuple[bool, bool]:
    """Return (members_intent, message_content_intent) from application flags.

    Discord sets GATEWAY_*_LIMITED bits (15/19) instead of full bits (14/18)
    for apps under 100 guilds even when the intents ARE enabled in the portal,
    so both variants must be accepted.
    """
    try:
        app = _api().request("GET", "/applications/@me")
        flags = int(app.get("flags", 0))
        members = bool(flags & ((1 << 14) | (1 << 15)))
        content = bool(flags & ((1 << 18) | (1 << 19)))
        return members, content
    except Exception as e:
        print(f"[!] Could not check application flags: {e}", flush=True)
        return False, False


def _privileged_intents_enabled() -> bool:
    members, content = _intents_flags()
    return members and content


async def _health_server():
    """Bind an HTTP port so hosts like Render detect the service as live."""
    port = int(os.environ.get("PORT", "8080"))
    try:
        from aiohttp import web
    except Exception as e:
        print(f"[!] Health server skipped (aiohttp missing): {e}", flush=True)
        return

    async def ok(_request):
        return web.Response(text="MCX BOT is alive ✅")

    async def yt_callback(request):
        if request.method == "GET":
            challenge = request.query.get("hub.challenge")
            if challenge:
                print(f"[YT] WebSub verified: mode={request.query.get('hub.mode')} topic={request.query.get('hub.topic')}", flush=True)
                return web.Response(text=challenge, status=200, content_type="text/plain")
            return web.Response(text="missing challenge", status=400)
        try:
            body = await request.read()
            text = body.decode("utf-8", "ignore")
            asyncio.create_task(_yt_handle_push(text))
        except Exception as e:
            print(f"[!] YouTube callback error: {e}", flush=True)
        return web.Response(text="OK", status=200)

    app = web.Application()
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    app.router.add_route("*", "/youtube/callback", yt_callback)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"[+] Health server listening on 0.0.0.0:{port}", flush=True)


def main():
    global STATE
    if not TOKEN:
        print("ERROR: DISCORD_BOT_TOKEN env required", file=sys.stderr)
        sys.exit(1)
    STATE = load_state()
    privileged = _privileged_intents_enabled()
    if not privileged:
        print(
            "[!] Privileged intents are OFF in Developer Portal -> starting LIMITED mode.\n"
            "    Enable BOTH toggles here, then restart the bot:\n"
            "    https://discord.com/developers/applications/1588077382986633358/bot\n"
            "    -> Privileged Gateway Intents -> Message Content Intent ON\n"
            "                                  -> Server Members Intent ON -> Save",
            flush=True,
        )
    bot = create_bot(privileged)
    global _BOT_CLIENT
    _BOT_CLIENT = bot

    async def _run():
        asyncio.create_task(_health_server())
        await bot.start(TOKEN)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
