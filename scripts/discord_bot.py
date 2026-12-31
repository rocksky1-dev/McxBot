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
import json
import os
import random
import re
import sys
import time
from collections import defaultdict, deque

import discord
from discord import app_commands

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from discord_server_setup import DiscordAPI  # noqa: E402
from mcx_ai import (  # noqa: E402
    AIError,
    MCX_HANDLE,
    OWNER_ID as AI_OWNER_ID,
    ROCK_HANDLE,
    TOP_OWNER_HANDLES,
    YOUTUBE_STREAMS,
    YOUTUBE_URL,
    YOUTUBE_VIDEOS,
    ai_configured,
    ai_model_name,
    analyze_messages_for_moderation,
    compact as ai_compact,
    extract_id,
    is_top_owner,
    run_agent,
    run_chat,
)
import discord_upload_emoji_packs as pack  # noqa: E402

GUILD_ID = int(os.environ.get("DISCORD_GUILD_ID", "1588073372632350734"))
TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
STATE_FILE = os.path.join(os.path.expanduser("~"), ".skynox_automod_state.json")

MEMBER_ROLE_NAMES = ["⛏️ ┃ ᴍᴇᴍʙᴇʀ", "⛏️ Member"]
MODLOG_CHANNEL_HINTS = ["ᴍᴏᴅ-ʟᴏɢꜱ", "mod-logs"]

ABUSE_WORDS = [
    "madarchod", "madrchod", "bhosdi", "bhosdike", "bhosda", "behenchod", "bhenchod",
    "bsdk", "bkl", "chutiya", "chutiye", "chutya", "gandu", "gaandu", "gandwe",
    "harami", "haramkhor", "haramzade", "kutta", "kutte", "kutti", "kuttya",
    "randi", "randwa", "lund", "lauda", "lodu", "jhatu", "kamina", "kamine",
    "saala", "sala", "bhadwa", "bhadwe", "terimaa", "teribaap", "maachod", "behcnod",
    "fuck", "fucking", "fucker", "motherfucker", "bitch", "bitches", "asshole",
    "bastard", "shit", "bullshit", "nigga", "nigger", "slut", "whore", "rape",
    "rapist", "porn", "xxx", "nudes", "sex", "bc", "bhosd",
]
ABUSE_PATTERN = re.compile(
    r"(?<![a-z])(" + "|".join(re.escape(w) for w in ABUSE_WORDS) + r")(?![a-z])"
)
LEET_MAP = str.maketrans({
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t",
    "@": "a", "$": "s", "!": "i", "|": "i", "+": "t",
})

MUTE_STEPS = [
    (1, 5 * 60, "5 minutes"),
    (2, 10 * 60, "10 minutes"),
    (3, 24 * 60 * 60, "1 day"),
]
FLOOD_WINDOW = 6.0
FLOOD_LIMIT = 7
VIOLATION_RESET = 24 * 60 * 60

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


def save_state(state: dict) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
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


async def _modlog(guild: discord.Guild, embed: discord.Embed):
    ch = _find_channel(guild, MODLOG_CHANNEL_HINTS)
    if ch:
        try:
            await ch.send(embed=embed)
        except Exception:
            pass


async def _apply_violation(message: discord.Message, reason: str):
    member = message.author
    if not isinstance(member, discord.Member) or member.bot or _is_staff(member):
        return None
    now = time.time()
    uid = str(member.id)
    rec = STATE["violations"].get(uid, {"count": 0, "last": 0})
    if now - rec.get("last", 0) > VIOLATION_RESET:
        rec["count"] = 0
    rec["count"] = int(rec.get("count", 0)) + 1
    rec["last"] = now
    STATE["violations"][uid] = rec
    save_state(STATE)

    seconds, label = _next_mute(rec["count"])
    until = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
    try:
        await member.timeout(until, reason=f"AutoMod: {reason} (violation #{rec['count']})")
    except Exception as e:
        print(f"[!] timeout failed for {member}: {e}", flush=True)
        return None

    try:
        await message.delete()
    except Exception:
        pass

    embed = discord.Embed(
        title="🔨 AutoMod Action",
        description=f"{member.mention} was muted for **{label}**.",
        color=0xE74C3C,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(name="Reason", value=reason, inline=True)
    embed.add_field(name="Violation", value=f"#{rec['count']}", inline=True)
    embed.add_field(name="Duration", value=label, inline=True)
    embed.set_footer(text="MCXSUPERX AutoMod • Made by RockSky1")
    await _modlog(message.guild, embed)

    try:
        note = await message.channel.send(
            f"🔇 {member.mention} ko **{label}** ke liye mute kiya gaya — {reason}"
        )
        await asyncio.sleep(8)
        try:
            await note.delete()
        except Exception:
            pass
    except Exception:
        pass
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
                "**Escalation:**\n"
                "• 1st violation → 🔇 **5 minutes** mute\n"
                "• 2nd violation → 🔇 **10 minutes** mute\n"
                "• 3rd+ violation → 🔇 **1 day** mute\n"
                "• 24h bina violation ke count reset ho jata hai\n\n"
                "Spam/flood aur abusive words dono detect honge."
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
        active = [
            (uid, rec) for uid, rec in viols.items()
            if time.time() - rec.get("last", 0) <= VIOLATION_RESET
        ]
        embed = discord.Embed(
            title="🛡️ AutoMod Status",
            color=0x2ECC71 if enabled else 0x95A5A6,
        )
        embed.add_field(name="State", value="✅ ON" if enabled else "🛑 OFF", inline=True)
        embed.add_field(name="Active Violations (24h)", value=str(len(active)), inline=True)
        embed.add_field(name="Flood Limit", value=f"{FLOOD_LIMIT} msgs / {int(FLOOD_WINDOW)}s", inline=True)
        embed.add_field(
            name="Escalation",
            value="1st → 5 min • 2nd → 10 min • 3rd+ → 1 day",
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
                         user_id: str, reason: str):
    now = time.time()
    uid = str(user_id)
    rec = STATE["violations"].get(uid, {"count": 0, "last": 0})
    if now - rec.get("last", 0) > VIOLATION_RESET:
        rec["count"] = 0
    rec["count"] = int(rec.get("count", 0)) + 1
    rec["last"] = now
    STATE["violations"][uid] = rec
    save_state(STATE)
    seconds, label = _rest_next_mute(rec["count"])
    until = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
    try:
        api.request("PATCH", f"/guilds/{guild_id}/members/{user_id}", {
            "communication_disabled_until": until.isoformat(),
        })
    except Exception as e:
        print(f"[!] REST timeout failed for {user_id}: {e}", flush=True)
        return None
    try:
        api.request("DELETE", f"/channels/{channel_id}/messages/{message_id}")
    except Exception:
        pass
    # post mod-log embed
    try:
        chans = api.request("GET", f"/guilds/{guild_id}/channels") or []
        modlog = None
        for c in chans:
            lname = c["name"].lower()
            if c.get("type") == 0 and ("ᴍᴏᴅ-ʟᴏɢꜱ" in lname or "mod-logs" in lname):
                modlog = c["id"]
                break
        if modlog:
            api.request("POST", f"/channels/{modlog}/messages", {
                "embeds": [{
                    "title": "🔨 AutoMod Action",
                    "description": f"<@{user_id}> was muted for **{label}**.",
                    "color": 0xE74C3C,
                    "fields": [
                        {"name": "Reason", "value": reason[:1000], "inline": True},
                        {"name": "Violation", "value": f"#{rec['count']}", "inline": True},
                        {"name": "Duration", "value": label, "inline": True},
                    ],
                    "footer": {"text": "MCXSUPERX AutoMod • Made by RockSky1"},
                }]
            })
    except Exception as e:
        print(f"[!] modlog post failed: {e}", flush=True)
    print(f"[mod] {user_id} muted {label} ({reason}) viol#{rec['count']}", flush=True)
    return seconds, label, rec["count"]


class RestAutoModPoller:
    """Polls channel messages over REST, so AutoMod works even without privileged intents."""

    def __init__(self):
        self.last_ids: dict[str, str] = {}
        self.primed = False
        self.user_times: dict[str, deque] = defaultdict(deque)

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
                # staff exemption (best effort: check member roles via cache-less REST is costly; check guild perms)
                reason = None
                if _is_invisible_spam(content):
                    reason = "Invisible / blank spam"
                else:
                    now = time.time()
                    dq = self.user_times[uid]
                    dq.append(now)
                    while dq and now - dq[0] > FLOOD_WINDOW:
                        dq.popleft()
                    if len(dq) >= FLOOD_LIMIT:
                        dq.clear()
                        reason = "Spam / flood (बहुत जल्दी messages)"
                    else:
                        lc = content.lower().translate(LEET_MAP)
                        norm = re.sub(r"(.)\1{2,}", r"\1", lc)
                        mm = ABUSE_PATTERN.search(lc) or ABUSE_PATTERN.search(norm)
                        if mm:
                            reason = f"Abusive language (`{mm.group(0)}`)"
                if reason:
                    await asyncio.to_thread(
                        rest_apply_violation, api, guild_id, cid, m["id"], uid, reason
                    )

    async def run(self, get_api, guild_id: str):
        while True:
            try:
                api = get_api()
                if not self.primed:
                    await self.init(api, guild_id)
                else:
                    await self.poll_once(api, guild_id)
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
    if agent_mode:
        result = await run_agent(
            guild, channel, actor, prompt,
            client=client, state=STATE, save_state=lambda: save_state(STATE),
            history=list(_AI_MEMORY[history_key]) if history_key else None,
            attachments=attachments,
        )
        reply = result.get("reply") or "Done."
        actions = result.get("actions") or []
        if history_key:
            hist = _AI_MEMORY[history_key]
            hist.append({"role": "user", "content": prompt[:1500]})
            hist.append({"role": "assistant", "content": reply[:1500]})
        return reply, actions, True
    hist = _AI_MEMORY[history_key] if history_key else deque(maxlen=8)
    reply = await run_chat(guild, actor, prompt, history=list(hist), attachments=attachments, state=STATE)
    hist.append({"role": "user", "content": prompt[:1500]})
    hist.append({"role": "assistant", "content": reply[:1500]})
    return reply, [], False


def _is_reply_to_bot(message: discord.Message, client) -> bool:
    ref = getattr(message, "reference", None)
    if not ref:
        return False
    resolved = getattr(ref, "resolved", None)
    try:
        return isinstance(resolved, discord.Message) and resolved.author.id == client.user.id
    except Exception:
        return False


async def _handle_ai_mention(message: discord.Message, client):
    if not ai_configured():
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
    raw = (os.environ.get("YOUTUBE_CHANNELS") or "").strip()
    if raw:
        items = [x.strip() for x in raw.split(",") if x.strip()]
    else:
        items = list(_YT_YTDLP_HANDLES)
    env_id = (os.environ.get("YOUTUBE_CHANNEL_ID") or "").strip()
    if env_id and env_id not in items:
        items.insert(0, env_id)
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


async def _fetch_yt_feed(channel_id: str) -> list[dict]:
    import aiohttp
    import xml.etree.ElementTree as ET
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    headers = {"User-Agent": "Mozilla/5.0 McxBot/1.0", "Accept": "application/atom+xml, application/xml, text/xml"}
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as sess:
        async with sess.get(url) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"YouTube feed HTTP {resp.status}")
            text = await resp.text()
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
        })
    return out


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
    """Poll all MCXSUPERX YouTube channels and post new videos with @everyone + Watch button."""
    interval = max(60, int(os.environ.get("YOUTUBE_POLL_SECONDS", "300")))
    await client.wait_until_ready()
    await asyncio.sleep(8)
    channels_to_watch: list[str] = []
    for src in _yt_sources():
        cid = await _resolve_yt_source(src)
        if cid and cid not in channels_to_watch:
            channels_to_watch.append(cid)
    if not channels_to_watch:
        print("[!] YouTube notifier OFF: could not resolve any channel ID (set YOUTUBE_CHANNELS in env)", flush=True)
        return
    print(f"[+] YouTube video notifier: ON (every {interval}s, channels: {', '.join(channels_to_watch)})", flush=True)
    while not client.is_closed():
        try:
            guild = client.get_guild(GUILD_ID)
            if guild is None:
                await asyncio.sleep(interval)
                continue
            for cid in list(channels_to_watch):
                try:
                    videos = await _fetch_yt_feed(cid)
                except Exception as e:
                    print(f"[!] YT feed error for {cid}: {e}", flush=True)
                    continue
                if not videos:
                    continue
                state = STATE
                store = state.setdefault("yt_last_video_ids", {})
                last_id = str(store.get(cid) or "")
                # migrate single-channel key
                if not last_id and cid == channels_to_watch[0]:
                    last_id = str(state.get("yt_last_video_id") or "")
                if not last_id:
                    store[cid] = videos[0]["id"]
                    state["yt_last_video_id"] = videos[0]["id"]
                    save_state(state)
                    print(f"[YT] Baseline set for {cid}: {videos[0]['id']}", flush=True)
                    continue
                new_videos = []
                for v in videos:
                    if v["id"] == last_id:
                        break
                    new_videos.append(v)
                if new_videos:
                    channel = _find_new_videos_channel(guild)
                    if channel is None:
                        print("[!] YouTube notifier: New Videos channel not found", flush=True)
                    else:
                        for v in reversed(new_videos[:3]):
                            try:
                                await _send_yt_notification(guild, channel, v)
                            except Exception as e:
                                print(f"[!] YT notify send failed: {e}", flush=True)
                    store[cid] = videos[0]["id"]
                    state["yt_last_video_id"] = videos[0]["id"]
                    save_state(state)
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
    action = str(item.get("action") or "review").lower()
    reason = str(item.get("reason") or "Inappropriate content")[:300]
    taken = []
    member = msg.author if isinstance(msg.author, discord.Member) else guild.get_member(msg.author.id)
    wants_timeout = sev in ("high", "medium") or action in ("timeout", "delete_timeout")
    if wants_timeout and member and not member.bot and member.id != guild.owner_id:
        try:
            me = guild.me
            if me and me.top_role and member.top_role and me.top_role.position > member.top_role.position:
                await member.timeout(datetime.timedelta(minutes=5), reason=f"AI Auto-Mod: {reason}")
                taken.append("⏱️ 5 minutes timeout applied")
            else:
                taken.append("⚠️ Timeout skipped (role hierarchy)")
        except Exception as e:
            taken.append(f"⚠️ Timeout failed: {e}")
    wants_delete = action in ("delete", "delete_timeout") or (sev == "high" and action != "review")
    if wants_delete:
        try:
            await msg.delete()
            taken.append("🗑️ Message deleted")
        except Exception as e:
            taken.append(f"⚠️ Delete failed: {e}")
    if not taken:
        taken.append("👁️ Flagged for moderator review")

    modlog = _find_channel(guild, MODLOG_CHANNEL_HINTS)
    color = 0xEF4444 if sev == "high" else (0xF59E0B if sev == "medium" else 0x1677FF)
    proof = (msg.content or "").strip()[:600] or "(attachment only)"
    att_links = [a.url for a in msg.attachments][:5]
    lines = [
        f"👤 **User:** {msg.author.mention} (`{msg.author}` | `{msg.author.id}`)",
        f"📍 **Channel:** {channel.mention}",
        f"🧠 **AI Reason:** {reason}",
        f"⚙️ **Action Taken:** {' • '.join(taken)}",
        f"🔗 **Jump:** [Open Message]({msg.jump_url})",
        f"📝 **Proof:**\n>>> {proof}",
    ]
    if att_links:
        lines.append("🖼️ **Attachments:** " + " • ".join(f"[file {i + 1}]({u})" for i, u in enumerate(att_links)))
    embed = discord.Embed(
        title=f"🚨 AI Chat Mod Report ({sev.upper()})",
        description="\n".join(lines)[:4000],
        color=color,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_thumbnail(url=msg.author.display_avatar.url)
    embed.set_footer(text="McxBot AI • Powered By RockSky1")
    if modlog:
        try:
            await modlog.send(
                content=f"🚨 AI Auto-Mod action on {msg.author.mention}" if wants_timeout else None,
                embed=embed,
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
            )
        except Exception as e:
            print(f"[!] AI modlog send failed: {e}", flush=True)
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
    # DM the owners (MCXSUPERX + RockSky1) about who abused
    for owner in _owner_members(guild):
        try:
            await owner.send(
                content=(
                    f"🚨 **AI Auto-Mod Report — kon gali/violation kar raha hai:**\n"
                    f"{msg.author.mention} (`{msg.author}` | `{msg.author.id}`) in {channel.mention}\n"
                    f"**Reason:** {reason}"
                ),
                embed=embed,
            )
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
    d.setdefault("users", {})
    d.setdefault("member_inviter", {})
    d.setdefault("invite_cache", {})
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
    return {
        "total": int(d.get("total", 0)),
        "real": int(d.get("real", 0)),
        "fake": int(d.get("fake", 0)),
        "left": int(d.get("left", 0)),
    }


async def _invite_snapshot(guild):
    try:
        invites = await guild.invites()
    except Exception as e:
        print(f"[!] Invite snapshot failed: {e}", flush=True)
        return
    root = _inv_root()
    cache = root["invite_cache"]
    current = set()
    for inv in invites:
        current.add(inv.code)
        cache[inv.code] = {
            "uses": inv.uses,
            "inviter": str(inv.inviter.id) if inv.inviter else "",
        }
    for code in list(cache):
        if code not in current:
            cache.pop(code, None)
    # Reconcile members who left while bot was offline
    try:
        if not LIMITED:
            present = {str(m.id) for m in guild.members}
            for mid, uid in list(root["member_inviter"].items()):
                if mid not in present:
                    root["member_inviter"].pop(mid, None)
                    st = root["users"].setdefault(uid, {"total": 0, "real": 0, "left": 0, "fake": 0})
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
            st["total"] = int(st.get("total", 0)) + 1
            st["real"] = int(st.get("real", 0)) + 1
            if delta > 1:
                st["fake"] = int(st.get("fake", 0)) + (delta - 1)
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

    invites = live_invites
    if invites is None:
        try:
            invites = await guild.invites()
        except Exception:
            invites = []
    active_codes = []
    for inv in (invites or []):
        try:
            if inv.inviter and inv.inviter.id == user.id:
                active_codes.append(f"`discord.gg/{inv.code}` — `{inv.uses}` use(s)")
        except Exception:
            continue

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
    for uid, st in root["users"].items():
        member = guild.get_member(int(uid)) if str(uid).isdigit() else None
        total = int(st.get("total", 0))
        real = int(st.get("real", 0))
        fake = int(st.get("fake", 0))
        left = int(st.get("left", 0))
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
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.")
            return
        member = interaction.guild.get_member(interaction.user.id) or interaction.user
        embed = await _invite_user_embed(interaction.guild, member)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="user", description="Kisi user ke invites dekho")
    async def user_cmd(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.")
            return
        embed = await _invite_user_embed(interaction.guild, user)
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="lb", description="Invite leaderboard (Next / Previous buttons)")
    async def lb(self, interaction: discord.Interaction):
        await interaction.response.defer()
        if interaction.guild is None:
            await interaction.followup.send("Ye command sirf server me chalegi.")
            return
        pages = _invite_leaderboard_pages(interaction.guild)
        view = InviteLeaderboardView(pages, interaction.guild) if len(pages) > 1 else None
        await interaction.followup.send(embed=pages[0], view=view)


def create_bot(privileged: bool):
    global LIMITED
    LIMITED = not privileged
    intents = discord.Intents.default()
    if privileged:
        intents.message_content = True
        intents.members = True
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)

    emoji_group = EmojiGroup()
    emoji_group.add_command(AddGroup())
    tree.add_command(emoji_group)
    tree.add_command(AutoModGroup())
    tree.add_command(RolesGroup())
    tree.add_command(InviteGroup())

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
        try:
            await client.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    name="over MCXSUPERX • /ai • /ping • McxBot by RockSky1",
                ),
                status=discord.Status.online,
            )
        except Exception:
            pass
        print(f"[+] AI: {'ON (' + ai_model_name() + ')' if ai_configured() else 'OFF (NVIDIA_API_KEY missing)'}", flush=True)
        await _startup_sync(client)

    async def _startup_sync(client):
        asyncio.create_task(_ai_chat_scanner(client))
        asyncio.create_task(_yt_video_notifier(client))
        async def _inv_init():
            await client.wait_until_ready()
            await asyncio.sleep(4)
            g = client.get_guild(GUILD_ID)
            if g:
                await _invite_snapshot(g)
                print("[+] Invite tracker: cache synced", flush=True)
        asyncio.create_task(_inv_init())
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
            content = (message.content or "").lower().translate(LEET_MAP)
            norm = re.sub(r"(.)\1{2,}", r"\1", content)
            m = ABUSE_PATTERN.search(content) or ABUSE_PATTERN.search(norm)
            if m:
                await _apply_violation(message, f"Abusive language (`{m.group(0)}`)")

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

    app = web.Application()
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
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

    async def _run():
        asyncio.create_task(_health_server())
        await bot.start(TOKEN)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
