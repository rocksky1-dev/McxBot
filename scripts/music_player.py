#!/usr/bin/env python3
"""McxBot Lavalink music lounge — wavelink 3.x / Lavalink v4.

Hardcoded public Lavalink fallback nodes (no environment variables needed).
Includes chat prefix ``play <song>``, full slash command set, a clean
now-playing controller panel and auto-managed "Chill VC" lounge.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Optional

import discord
from discord import app_commands

try:  # wavelink is installed from requirements.txt on Render
    import wavelink  # type: ignore

    WAVELINK_AVAILABLE = True
except Exception as _wl_err:  # pragma: no cover - local fallback
    wavelink = None  # type: ignore
    WAVELINK_AVAILABLE = False
    WAVELINK_ERROR = str(_wl_err)

# ---------------------------------------------------------------------------
# Hardcoded Lavalink v4 nodes (verified public fallbacks, no env required)
# ---------------------------------------------------------------------------
LAVALINK_NODES = [
    {
        "identifier": "mcx-serenetia",
        "uri": "https://lavalinkv4.serenetia.com:443",
        "password": "https://seretia.link/discord",
    },
    {
        "identifier": "mcx-millohost",
        "uri": "https://lava-v4.millohost.my.id:443",
        "password": "https://discord.gg/mjS5J2K3ep",
    },
    {
        "identifier": "mcx-naig",
        "uri": "https://lavalink.naig.me:443",
        "password": "naig1229",
    },
]

MUSIC_COLOR = 0x5865F2
MUSIC_COLOR_OK = 0x57F287
MUSIC_COLOR_ERR = 0xED4245
MUSIC_FOOTER = "McxBot Music • Powered By RockSky1"
CHILL_VC_NAME = "🔊┃ Chill VC"
MUSIC_PREFIX_RE = re.compile(r"^(?:play|!play|\.play|\?play)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)

_SMALLCAPS_MAP = str.maketrans({
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g",
    "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k", "ʟ": "l", "ᴍ": "m", "ɴ": "n",
    "ᴏ": "o", "ᴘ": "p", "ǫ": "q", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u",
    "ᴠ": "v", "ᴡ": "w", "ʏ": "y", "ᴢ": "z", "０": "0", "１": "1", "２": "2",
    "３": "3", "４": "4", "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
})


def _norm(text: str) -> str:
    return (text or "").translate(_SMALLCAPS_MAP).lower()


def _fmt_ms(ms: Any) -> str:
    try:
        total = max(0, int(ms or 0) // 1000)
    except Exception:
        total = 0
    if total >= 3600:
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}"
    m, s = divmod(total, 60)
    return f"{m}:{s:02d}"


def _progress_bar(position: Any, length: Any, size: int = 14) -> str:
    try:
        pos = max(0, int(position or 0))
        total = max(1, int(length or 1))
    except Exception:
        pos, total = 0, 1
    ratio = min(1.0, pos / total)
    idx = min(size - 1, int(ratio * size))
    return "▬" * idx + "🔘" + "▬" * (size - idx - 1)


def _safe_art(track: Any) -> Optional[str]:
    art = getattr(track, "artwork", None) or getattr(track, "artwork_url", None)
    if isinstance(art, str) and art.startswith("http"):
        return art
    uri = getattr(track, "uri", None)
    if isinstance(uri, str):
        m = re.search(r"(?:v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})", uri)
        if m:
            return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
    return None


def _track_title(track: Any) -> str:
    return str(getattr(track, "title", None) or "Unknown track")


def _track_author(track: Any) -> str:
    return str(getattr(track, "author", None) or "Unknown artist")


def _track_uri(track: Any) -> Optional[str]:
    uri = getattr(track, "uri", None) or getattr(track, "url", None)
    return uri if isinstance(uri, str) and uri.startswith("http") else None


def _track_length(track: Any) -> int:
    try:
        return int(getattr(track, "length", 0) or 0)
    except Exception:
        return 0


def _requester_of(track: Any) -> Optional[str]:
    try:
        name = getattr(track.extras, "requester_name", None)
        if name:
            return str(name)
    except Exception:
        pass
    return None


def _set_requester(track: Any, member: discord.Member) -> None:
    try:
        track.extras = {
            "requester_id": int(member.id),
            "requester_name": str(getattr(member, "display_name", None) or member.name),
        }
    except Exception:
        pass


def _track_line(track: Any, index: Optional[int] = None) -> str:
    title = _track_title(track)
    author = _track_author(track)
    length = _fmt_ms(_track_length(track)) if _track_length(track) else "LIVE"
    uri = _track_uri(track)
    title_md = f"[{discord.utils.escape_markdown(title[:52])}]({uri})" if uri else discord.utils.escape_markdown(title[:52])
    prefix = f"`{index:02d}.` " if index is not None else ""
    return f"{prefix}{title_md} — *{discord.utils.escape_markdown(author[:28])}* `{length}`"


def _music_footer(embed: discord.Embed) -> discord.Embed:
    embed.set_footer(text=MUSIC_FOOTER)
    return embed


def _err_embed(msg: str) -> discord.Embed:
    emb = discord.Embed(description=f"❌ {msg}", color=MUSIC_COLOR_ERR)
    return _music_footer(emb)


class MusicError(Exception):
    pass


class MusicPlayer:
    """Owns wavelink connection, panel messages and the Chill VC lounge."""

    def __init__(self, client: discord.Client, state: dict, save_state=None):
        self.client = client
        self.state = state if isinstance(state, dict) else {}
        self.save_state = save_state
        self._started = False
        self._start_lock = asyncio.Lock()
        self._panel_locks: dict[int, asyncio.Lock] = {}
        self._tasks_started = False
        self._chill_connecting = False

    # ------------------------------------------------------------------ state
    def _music_state(self) -> dict:
        return self.state.setdefault("music", {})

    def _persist(self) -> None:
        try:
            if callable(self.save_state):
                self.save_state(self.state)
        except Exception:
            pass

    # ------------------------------------------------------------------ wavelink
    async def start(self) -> None:
        if not WAVELINK_AVAILABLE:
            print(f"[!] Music disabled: wavelink import failed ({WAVELINK_ERROR})", flush=True)
            return
        async with self._start_lock:
            if self._started:
                return
            self._started = True
            nodes = []
            for cfg in LAVALINK_NODES:
                try:
                    nodes.append(
                        wavelink.Node(
                            identifier=cfg["identifier"],
                            uri=cfg["uri"],
                            password=cfg["password"],
                            retries=0,
                            inactive_player_timeout=300,
                        )
                    )
                except Exception as e:
                    print(f"[!] Lavalink node init failed {cfg.get('identifier')}: {e}", flush=True)
            try:
                await wavelink.Pool.connect(nodes=nodes, client=self.client)
                connected = [n.identifier for n in wavelink.Pool.nodes.values() if n.status.name == "CONNECTED"]
                print(f"[+] Lavalink: {len(connected)} node(s) connected {connected}", flush=True)
            except Exception as e:
                print(f"[!] Lavalink connect error: {e}", flush=True)

    def _node_ready(self) -> bool:
        if not WAVELINK_AVAILABLE:
            return False
        try:
            wavelink.Pool.get_node()
            return True
        except Exception:
            return False

    async def _ensure_nodes(self) -> None:
        if not WAVELINK_AVAILABLE:
            raise MusicError("Music player install nahi hai. Bot restart/redeploy ke baad try karo.")
        if not self._node_ready():
            try:
                await asyncio.wait_for(wavelink.Pool.reconnect(), timeout=12)
            except Exception:
                pass
        if not self._node_ready():
            raise MusicError("Music nodes abhi connect ho rahe hain. Thoda wait karke phir try karo.")

    # ------------------------------------------------------------------ helpers
    def get_player(self, guild: Optional[discord.Guild]) -> Any:
        if guild is None or not WAVELINK_AVAILABLE:
            return None
        vc = guild.voice_client
        if isinstance(vc, wavelink.Player):
            return vc
        return None

    async def _ensure_player(self, channel: discord.VoiceChannel) -> Any:
        await self._ensure_nodes()
        guild = channel.guild
        player = self.get_player(guild)
        if player is not None and player.connected:
            try:
                if getattr(player, "channel", None) != channel:
                    await player.move_to(channel, timeout=20, self_deaf=True)
            except Exception as e:
                print(f"[!] music move_to failed: {e}", flush=True)
            return player
        existing = guild.voice_client
        if existing is not None:
            try:
                if existing.is_connected():
                    await existing.disconnect(force=True)
            except Exception:
                pass
        try:
            player = await asyncio.wait_for(
                channel.connect(cls=wavelink.Player, self_deaf=True, timeout=25),
                timeout=30,
            )
        except Exception as e:
            raise MusicError(f"Voice channel connect nahi ho paya: {str(e)[:120]}")
        try:
            player.autoplay = wavelink.AutoPlayMode.disabled
        except Exception:
            pass
        return player

    async def _search(self, query: str) -> Any:
        query = (query or "").strip()
        if not query:
            raise MusicError("Song ka naam ya link bhejo. Example: `play Kesariya`")
        if len(query) > 300:
            query = query[:300]
        errors = []
        sources = [wavelink.TrackSource.YouTubeMusic, wavelink.TrackSource.YouTube]
        try:
            sources.append(wavelink.TrackSource.SoundCloud)
        except Exception:
            pass
        for src in sources:
            try:
                res = await wavelink.Playable.search(query, source=src)
                if res:
                    return res
            except Exception as e:
                errors.append(str(e)[:80])
                continue
        if errors:
            print(f"[!] music search failed: {errors[:2]}", flush=True)
        raise MusicError("Koi song nahi mila. Spelling check karke dobara try karo.")

    # ------------------------------------------------------------------ embeds
    def now_playing_embed(self, player: Any, guild: discord.Guild) -> discord.Embed:
        current = getattr(player, "current", None) if player is not None else None
        if current is None:
            return self.standby_embed(guild)
        length = _track_length(current)
        pos = int(getattr(player, "position", 0) or 0)
        bar = _progress_bar(pos, length)
        paused = bool(getattr(player, "paused", False))
        status = "⏸️ Paused" if paused else "▶️ Playing"
        mode = "Off"
        qcount = 0
        try:
            qmode = player.queue.mode.name if hasattr(player.queue.mode, "name") else str(player.queue.mode)
            mode = {"normal": "Off", "loop": "Track", "loop_all": "Queue"}.get(qmode, qmode)
            qcount = len(player.queue)
        except Exception:
            pass
        vol = int(getattr(player, "volume", 100) or 0)
        uri = _track_uri(current)
        title = discord.utils.escape_markdown(_track_title(current))[:80]
        author = discord.utils.escape_markdown(_track_author(current))[:60]
        title_md = f"[{title}]({uri})" if uri else f"**{title}**"
        requester = _requester_of(current)
        desc = [
            f"### {title_md}",
            f"`{author}`",
            "",
            f"`{bar}`",
            f"`{_fmt_ms(pos)} / {_fmt_ms(length) if length else 'LIVE'}`  •  **{status}**",
            "",
            f"🔊 Volume `{vol}%`  •  🔁 Loop `{mode}`  •  📜 Queue `{qcount}`",
        ]
        vc_id = self._chill_vc_id(guild)
        if requester:
            desc.append(f"🎧 Requested by **{discord.utils.escape_markdown(requester)}**")
        if vc_id:
            desc.append(f"🔊 Lounge: <#{vc_id}> — click to jump in & listen")
        emb = discord.Embed(description="\n".join(desc), color=MUSIC_COLOR)
        art = _safe_art(current)
        if art:
            emb.set_thumbnail(url=art)
        emb.set_author(name="McxBot Music • Now Playing")
        return _music_footer(emb)

    def standby_embed(self, guild: discord.Guild) -> discord.Embed:
        vc_id = self._chill_vc_id(guild)
        vc_line = f"**Chill VC:** <#{vc_id}> — click the channel to jump in & listen." if vc_id else "**Chill VC** is getting ready."
        emb = discord.Embed(
            title="🎵 𝐌𝐂𝐱𝐁𝐨𝐭 𝐌𝐮𝐬𝐢𝐜 𝐋𝐨𝐮𝐧𝐠𝐞",
            description=(
                f"{vc_line}\n\n"
                "Use **`play <song name>`** in chat or **`/play <song name>`** to start the music.\n"
                "`/pause` `/resume` `/skip` `/queue` `/nowplaying` `/volume` `/loop` `/shuffle` `/disconnect`"
            ),
            color=MUSIC_COLOR,
        )
        emb.set_author(name="McxBot Music • Powered By RockSky1")
        return _music_footer(emb)

    def queue_embed(self, player: Any, guild: discord.Guild) -> discord.Embed:
        current = getattr(player, "current", None) if player else None
        if not current:
            emb = discord.Embed(description="📜 Queue khali hai. `play <song>` se music start karo.", color=MUSIC_COLOR)
            return _music_footer(emb)
        lines = ["**Now Playing**", _track_line(current), ""]
        upcoming = []
        try:
            upcoming = list(player.queue)[:10]
            total = len(player.queue)
        except Exception:
            total = 0
        if upcoming:
            lines.append(f"**Up Next**  `{total} track(s)`")
            for i, t in enumerate(upcoming, start=1):
                lines.append(_track_line(t, i))
            if total > 10:
                lines.append(f"...and **{total - 10}** more")
        else:
            lines.append("**Up Next** — koi track nahi, sirf current song chal raha hai.")
        emb = discord.Embed(title="📜 𝐐𝐮𝐞𝐮𝐞", description="\n".join(lines)[:4000], color=MUSIC_COLOR)
        art = _safe_art(current)
        if art:
            emb.set_thumbnail(url=art)
        return _music_footer(emb)

    def view_for(self, guild: discord.Guild) -> "MusicControlView":
        player = self.get_player(guild)
        vc_id = self._chill_vc_id(guild)
        view = MusicControlView(self, guild)
        if vc_id:
            view.add_item(
                discord.ui.Button(
                    label="Join Chill VC",
                    emoji="🔊",
                    style=discord.ButtonStyle.link,
                    url=f"https://discord.com/channels/{guild.id}/{vc_id}",
                    row=2,
                )
            )
        return view

    # ------------------------------------------------------------------ panel
    def _panel_lock(self, gid: int) -> asyncio.Lock:
        lock = self._panel_locks.get(gid)
        if lock is None:
            lock = asyncio.Lock()
            self._panel_locks[gid] = lock
        return lock

    def _panel_channel(self, guild: discord.Guild) -> Optional[discord.TextChannel]:
        ms = self._music_state()
        info = ms.get("panel") or {}
        cid = info.get("channel_id")
        if cid:
            try:
                ch = guild.get_channel(int(cid))
                if isinstance(ch, discord.TextChannel):
                    return ch
            except Exception:
                pass
        prefs = ("general", "ᴄʜᴀᴛ", "chat", "bot-command", "ʙᴏᴛ-ᴄᴏᴍᴍᴀɴᴅ", "music")
        for want in prefs:
            for ch in guild.text_channels:
                if want in _norm(ch.name):
                    try:
                        perms = ch.permissions_for(guild.me)
                        if perms.send_messages and perms.embed_links:
                            return ch
                    except Exception:
                        return ch
        for ch in guild.text_channels:
            try:
                perms = ch.permissions_for(guild.me)
                if perms.send_messages and perms.embed_links:
                    return ch
            except Exception:
                continue
        return None

    async def refresh_panel(self, guild: Optional[discord.Guild], create_if_missing: bool = True) -> None:
        if guild is None or self.client.user is None:
            return
        lock = self._panel_lock(guild.id)
        if lock.locked():
            return
        async with lock:
            try:
                ch = self._panel_channel(guild)
                if ch is None:
                    return
                player = self.get_player(guild)
                emb = self.now_playing_embed(player, guild)
                view = self.view_for(guild)
                ms = self._music_state()
                info = ms.get("panel") or {}
                msg = None
                if info.get("message_id") and int(info.get("channel_id", 0) or 0) == ch.id:
                    try:
                        msg = await ch.fetch_message(int(info["message_id"]))
                    except Exception:
                        msg = None
                if msg is not None:
                    await msg.edit(embed=emb, view=view)
                elif create_if_missing:
                    msg = await ch.send(embed=emb, view=view)
                    ms["panel"] = {"channel_id": str(ch.id), "message_id": str(msg.id)}
                    self._persist()
            except Exception as e:
                print(f"[!] music panel update failed: {e}", flush=True)

    # ------------------------------------------------------------------ chill vc
    def _chill_vc_id(self, guild: Optional[discord.Guild]) -> Optional[int]:
        if guild is None:
            return None
        info = self._music_state().get("chill_vc") or {}
        if info.get("guild_id") == str(guild.id) and info.get("vc_id"):
            try:
                ch = guild.get_channel(int(info["vc_id"]))
                if isinstance(ch, discord.VoiceChannel):
                    return ch.id
            except Exception:
                pass
        vc = self._find_chill_vc(guild)
        return vc.id if vc else None

    def _find_chill_vc(self, guild: discord.Guild) -> Optional[discord.VoiceChannel]:
        for vc in guild.voice_channels:
            n = _norm(vc.name)
            if "chill" in n and ("vc" in n or "voice" in n or n.strip() == "chill"):
                return vc
            if "chillvc" in n.replace(" ", ""):
                return vc
        return None

    async def ensure_chill_vc(self, guild: Optional[discord.Guild], connect: bool = True) -> Optional[discord.VoiceChannel]:
        if guild is None:
            return None
        vc = self._find_chill_vc(guild)
        if vc is None:
            cat = None
            for c in guild.categories:
                n = _norm(c.name)
                if any(k in n for k in ("mc/smp", "mc", "smp", "gaming", "community", "ᴠᴏɪᴄᴇ")):
                    cat = c
                    break
            try:
                vc = await guild.create_voice_channel(
                    name=CHILL_VC_NAME,
                    category=cat,
                    reason="Auto-create Chill VC music lounge",
                    user_limit=0,
                )
                print(f"[+] Music: created voice channel {vc.name} ({vc.id})", flush=True)
            except Exception as e:
                print(f"[!] Chill VC create failed: {e}", flush=True)
                return None
        ms = self._music_state()
        ms["chill_vc"] = {"guild_id": str(guild.id), "vc_id": str(vc.id)}
        self._persist()
        if connect and self._node_ready() and not self._chill_connecting:
            player = self.get_player(guild)
            if player is None or not player.connected:
                self._chill_connecting = True
                try:
                    await self._ensure_player(vc)
                    print(f"[+] Music: bot joined {vc.name}", flush=True)
                except Exception as e:
                    print(f"[!] Chill VC auto-join failed: {e}", flush=True)
                finally:
                    self._chill_connecting = False
        return vc

    async def on_ready(self) -> None:
        await self.start()
        if not WAVELINK_AVAILABLE:
            return
        try:
            g = self.client.get_guild(self._guild_id())
        except Exception:
            g = None
        if g is None and self.client.guilds:
            g = self.client.guilds[0]
        if g is None:
            return
        await self.ensure_chill_vc(g, connect=True)
        await self.refresh_panel(g, create_if_missing=True)
        if not self._tasks_started:
            self._tasks_started = True
            asyncio.create_task(self._background_loop())

    def _guild_id(self) -> int:
        try:
            return int(getattr(self, "guild_id", 0) or 0)
        except Exception:
            return 0

    async def _background_loop(self) -> None:
        tick = 0
        while not self.client.is_closed():
            await asyncio.sleep(18)
            tick += 1
            try:
                for g in list(self.client.guilds):
                    p = self.get_player(g)
                    if p is not None and getattr(p, "current", None) is not None:
                        await self.refresh_panel(g, create_if_missing=False)
            except Exception:
                pass
            if tick % 6 == 0:
                try:
                    if WAVELINK_AVAILABLE and not self._node_ready():
                        await asyncio.wait_for(wavelink.Pool.reconnect(), timeout=12)
                except Exception:
                    pass

    # ------------------------------------------------------------------ wavelink events
    async def handle_track_start(self, payload: Any) -> None:
        player = getattr(payload, "player", None)
        guild = getattr(player, "guild", None)
        if guild is not None:
            await asyncio.sleep(0.15)
            await self.refresh_panel(guild, create_if_missing=False)

    async def handle_track_end(self, payload: Any) -> None:
        player = getattr(payload, "player", None)
        guild = getattr(player, "guild", None)
        if guild is not None:
            await asyncio.sleep(1.0)
            await self.refresh_panel(guild, create_if_missing=False)

    async def handle_node_ready(self, payload: Any) -> None:
        node = getattr(payload, "node", None)
        print(f"[+] Lavalink node ready: {getattr(node, 'identifier', node)}", flush=True)
        try:
            g = self.client.get_guild(self._guild_id())
        except Exception:
            g = None
        if g is None and self.client.guilds:
            g = self.client.guilds[0]
        if g is not None:
            await self.ensure_chill_vc(g, connect=True)
            await self.refresh_panel(g, create_if_missing=False)

    async def handle_inactive(self, player: Any) -> None:
        guild = getattr(player, "guild", None)
        if guild is not None:
            await self.refresh_panel(guild, create_if_missing=False)

    # ------------------------------------------------------------------ core actions
    async def play(self, guild: discord.Guild, member: discord.Member, query: str) -> tuple[discord.Embed, Any]:
        vc = getattr(getattr(member, "voice", None), "channel", None)
        if vc is None:
            raise MusicError("Pehle kisi voice channel mein join karo, phir `play <song>` bhejo.")
        await self._ensure_nodes()
        player = await self._ensure_player(vc)
        result = await self._search(query)
        is_playlist = WAVELINK_AVAILABLE and isinstance(result, wavelink.Playlist)
        tracks = list(result)
        if not tracks:
            raise MusicError("Koi song nahi mila. Dobara try karo.")
        try:
            current_queue_len = len(player.queue)
        except Exception:
            current_queue_len = 0
        if current_queue_len >= 100:
            raise MusicError("Queue full hai (100 tracks). Pehle kuch tracks finish hone do.")
        if len(tracks) > 100:
            tracks = tracks[:100]
        for t in tracks:
            _set_requester(t, member)
        was_playing = bool(getattr(player, "playing", False))
        if is_playlist:
            if was_playing:
                try:
                    player.queue.put(tracks)
                except Exception:
                    for t in tracks:
                        player.queue.put(t)
                emb = discord.Embed(
                    title="📥 𝐏𝐥𝐚𝐲𝐥𝐢𝐬𝐭 𝐀𝐝𝐝𝐞𝐝",
                    description=(
                        f"**{discord.utils.escape_markdown(str(getattr(result, 'name', 'Playlist'))[:70])}**\n"
                        f"`{len(tracks)} tracks` added to queue • position `#{len(player.queue)}`"
                    ),
                    color=MUSIC_COLOR_OK,
                )
            else:
                try:
                    player.queue.put(tracks[1:])
                except Exception:
                    for t in tracks[1:]:
                        player.queue.put(t)
                await player.play(tracks[0])
                emb = discord.Embed(
                    title="▶️ 𝐍𝐨𝐰 𝐏𝐥𝐚𝐲𝐢𝐧𝐠",
                    description=(
                        f"**{discord.utils.escape_markdown(str(getattr(result, 'name', 'Playlist'))[:70])}**\n"
                        + _track_line(tracks[0])
                        + f"\n\n📜 `{len(tracks)} tracks` queued"
                    ),
                    color=MUSIC_COLOR_OK,
                )
                art = _safe_art(tracks[0])
                if art:
                    emb.set_thumbnail(url=art)
        else:
            track = tracks[0]
            if was_playing:
                player.queue.put(track)
                pos = len(player.queue)
                emb = discord.Embed(
                    title="📥 𝐀𝐝𝐝𝐞𝐝 𝐓𝐨 𝐐𝐮𝐞𝐮𝐞",
                    description=f"{_track_line(track)}\n\n📜 Queue position `#{pos}`",
                    color=MUSIC_COLOR_OK,
                )
                art = _safe_art(track)
                if art:
                    emb.set_thumbnail(url=art)
            else:
                await player.play(track)
                emb = discord.Embed(
                    title="▶️ 𝐍𝐨𝐰 𝐏𝐥𝐚𝐲𝐢𝐧𝐠",
                    description=(
                        f"{_track_line(track)}\n"
                        f"🎧 Requested by **{discord.utils.escape_markdown(member.display_name)}**"
                    ),
                    color=MUSIC_COLOR_OK,
                )
                art = _safe_art(track)
                if art:
                    emb.set_thumbnail(url=art)
        _music_footer(emb)
        await self.refresh_panel(guild, create_if_missing=True)
        return emb, self.view_for(guild)

    def _need_player(self, guild: discord.Guild) -> Any:
        player = self.get_player(guild)
        if player is None or not getattr(player, "connected", False):
            raise MusicError("Bot abhi kisi voice channel mein nahi hai. Pehle `play <song>` ya `/join` use karo.")
        return player

    async def pause(self, guild: discord.Guild) -> discord.Embed:
        player = self._need_player(guild)
        if not getattr(player, "current", None):
            raise MusicError("Koi song play nahi ho raha.")
        await player.pause(True)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description="⏸️ **Paused** — `/resume` se wapas chalu karo.", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def resume(self, guild: discord.Guild) -> discord.Embed:
        player = self._need_player(guild)
        if not getattr(player, "current", None):
            raise MusicError("Koi song play nahi ho raha.")
        await player.pause(False)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description="▶️ **Resumed** — music wapas chalu hai.", color=MUSIC_COLOR_OK)
        return _music_footer(emb)

    async def skip(self, guild: discord.Guild) -> discord.Embed:
        player = self._need_player(guild)
        old = getattr(player, "current", None)
        if old is None:
            raise MusicError("Skip karne ke liye koi song play nahi ho raha.")
        nxt = None
        try:
            if len(player.queue) > 0:
                nxt = player.queue[0]
        except Exception:
            pass
        await player.skip(force=True)
        await asyncio.sleep(0.2)
        desc = f"⏭️ Skipped **{discord.utils.escape_markdown(_track_title(old)[:60])}**"
        if nxt is not None:
            desc += f"\n▶️ Up next: **{discord.utils.escape_markdown(_track_title(nxt)[:60])}**"
        emb = discord.Embed(description=desc, color=MUSIC_COLOR)
        await self.refresh_panel(guild, create_if_missing=False)
        return _music_footer(emb)

    async def stop(self, guild: discord.Guild) -> discord.Embed:
        player = self._need_player(guild)
        try:
            player.queue.reset()
        except Exception:
            try:
                player.queue.clear()
            except Exception:
                pass
        if getattr(player, "current", None):
            try:
                await player.skip(force=True)
            except Exception:
                pass
        await asyncio.sleep(0.25)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description="⏹️ **Stopped** — queue clear kar diya gaya.", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def shuffle(self, guild: discord.Guild) -> discord.Embed:
        player = self._need_player(guild)
        try:
            if len(player.queue) < 2:
                raise MusicError("Shuffle ke liye queue mein kam se kam 2 tracks hone chahiye.")
            player.queue.shuffle()
        except MusicError:
            raise
        except Exception as e:
            raise MusicError(f"Shuffle failed: {str(e)[:80]}")
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description=f"🔀 **Queue shuffled** — `{len(player.queue)} track(s)`", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def loop(self, guild: discord.Guild, mode: Optional[str] = None) -> discord.Embed:
        player = self._need_player(guild)
        q = player.queue
        cur = "normal"
        try:
            cur = q.mode.name
        except Exception:
            pass
        if not mode:
            order = {"normal": "loop", "loop": "loop_all", "loop_all": "normal"}
            target = order.get(cur, "normal")
        else:
            target = {"off": "normal", "normal": "normal", "track": "loop", "loop": "loop", "song": "loop",
                      "queue": "loop_all", "loop_all": "loop_all", "all": "loop_all"}.get(mode.lower(), "normal")
        try:
            q.mode = {
                "normal": wavelink.QueueMode.normal,
                "loop": wavelink.QueueMode.loop,
                "loop_all": wavelink.QueueMode.loop_all,
            }[target]
        except Exception as e:
            raise MusicError(f"Loop set nahi ho paya: {str(e)[:80]}")
        labels = {"normal": "Off", "loop": "Track loop 🔂", "loop_all": "Queue loop 🔁"}
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description=f"🔁 **Loop mode:** `{labels[target]}`", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def volume(self, guild: discord.Guild, level: Optional[int] = None) -> discord.Embed:
        player = self._need_player(guild)
        if level is None:
            emb = discord.Embed(description=f"🔊 Current volume: **`{int(player.volume)}%`**", color=MUSIC_COLOR)
            return _music_footer(emb)
        level = max(0, min(200, int(level)))
        await player.set_volume(level)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description=f"🔊 Volume set to **`{level}%`**", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def change_volume(self, guild: discord.Guild, delta: int) -> discord.Embed:
        player = self._need_player(guild)
        level = max(0, min(200, int(player.volume) + int(delta)))
        await player.set_volume(level)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description=f"🔊 Volume: **`{level}%`**", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def seek(self, guild: discord.Guild, seconds: int) -> discord.Embed:
        player = self._need_player(guild)
        cur = getattr(player, "current", None)
        if cur is None:
            raise MusicError("Seek ke liye koi song play nahi ho raha.")
        pos = max(0, int(player.position) + int(seconds) * 1000)
        length = _track_length(cur)
        if length:
            pos = min(pos, max(0, length - 1000))
        await player.seek(pos)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description=f"⏩ Seeked to **`{_fmt_ms(pos)}`**", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def disconnect(self, guild: discord.Guild) -> discord.Embed:
        player = self.get_player(guild)
        if player is None:
            raise MusicError("Bot voice channel mein nahi hai.")
        try:
            player.queue.reset()
        except Exception:
            pass
        try:
            await player.disconnect()
        except Exception as e:
            print(f"[!] music disconnect error: {e}", flush=True)
        await asyncio.sleep(0.3)
        await self.refresh_panel(guild, create_if_missing=False)
        emb = discord.Embed(description="👋 **Disconnected** — Chill VC mein wapas aane ke liye `/join` use karo.", color=MUSIC_COLOR)
        return _music_footer(emb)

    async def join(self, guild: discord.Guild, member: discord.Member) -> discord.Embed:
        vc = getattr(getattr(member, "voice", None), "channel", None)
        if vc is None:
            vc = self._find_chill_vc(guild)
        if vc is None:
            vc = await self.ensure_chill_vc(guild, connect=False)
        if vc is None:
            raise MusicError("Koi voice channel nahi mila aur Chill VC create nahi ho paya.")
        await self._ensure_nodes()
        await self._ensure_player(vc)
        await self.refresh_panel(guild, create_if_missing=True)
        emb = discord.Embed(
            description=f"🔊 Joined **{discord.utils.escape_markdown(vc.name)}** — ab `play <song>` bhejo aur sunna shuru karo.",
            color=MUSIC_COLOR_OK,
        )
        return _music_footer(emb)

    async def now_playing(self, guild: discord.Guild) -> tuple[discord.Embed, Any]:
        player = self.get_player(guild)
        if player is None or getattr(player, "current", None) is None:
            emb = self.standby_embed(guild)
        else:
            emb = self.now_playing_embed(player, guild)
        return emb, self.view_for(guild)

    async def queue(self, guild: discord.Guild) -> discord.Embed:
        player = self.get_player(guild)
        if player is None:
            raise MusicError("Queue khali hai. Pehle `play <song>` bhejo.")
        return self.queue_embed(player, guild)

    # ------------------------------------------------------------------ chat prefix
    async def handle_message(self, message: discord.Message) -> bool:
        if not message.guild or message.author.bot:
            return False
        if message.guild.id != self._guild_id() and self._guild_id() != 0:
            return False
        content = (message.content or "").strip()
        if not content or content.startswith("/"):
            return False
        m = MUSIC_PREFIX_RE.match(content)
        if not m:
            return False
        query = (m.group(1) or "").strip()
        if not query:
            try:
                await message.reply(
                    embed=_err_embed("Usage: `play <song name or YouTube link>` — example: `play Kesariya`"),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                pass
            return True
        member = message.author if isinstance(message.author, discord.Member) else message.guild.get_member(message.author.id)
        if member is None:
            return True
        try:
            emb, view = await self.play(message.guild, member, query)
            await message.reply(
                embed=emb,
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except MusicError as e:
            try:
                await message.reply(embed=_err_embed(str(e)), allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                pass
        except Exception as e:
            print(f"[!] music play error: {e}", flush=True)
            try:
                await message.reply(
                    embed=_err_embed("Music play nahi ho paya. Thoda wait karke dobara try karo."),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                pass
        return True


class MusicControlView(discord.ui.View):
    def __init__(self, music: MusicPlayer, guild: discord.Guild):
        super().__init__(timeout=None)
        self.music = music
        self.guild = guild
        self._add("Pause / Resume", "⏯️", self._pause, discord.ButtonStyle.primary, row=0)
        self._add("Skip", "⏭️", self._skip, discord.ButtonStyle.secondary, row=0)
        self._add("Stop", "⏹️", self._stop, discord.ButtonStyle.danger, row=0)
        self._add("Shuffle", "🔀", self._shuffle, discord.ButtonStyle.secondary, row=0)
        self._add("Loop", "🔁", self._loop, discord.ButtonStyle.secondary, row=0)
        self._add("Vol −", "🔉", self._vol_down, discord.ButtonStyle.secondary, row=1)
        self._add("Vol +", "🔊", self._vol_up, discord.ButtonStyle.secondary, row=1)
        self._add("Queue", "📜", self._queue, discord.ButtonStyle.secondary, row=1)
        self._add("+10s", "⏩", self._seek_fwd, discord.ButtonStyle.secondary, row=1)
        self._add("Disconnect", "🚪", self._disconnect, discord.ButtonStyle.danger, row=1)

    def _add(self, label, emoji, cb, style, row):
        btn = discord.ui.Button(label=label, emoji=emoji, style=style, row=row)
        btn.callback = cb
        self.add_item(btn)

    async def _reply(self, interaction: discord.Interaction, text: str = None, emb: discord.Embed = None, ephemeral: bool = True):
        try:
            await interaction.response.send_message(
                content=text,
                embed=emb,
                ephemeral=ephemeral,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            pass

    async def _run(self, interaction: discord.Interaction, action):
        guild = interaction.guild or self.guild
        try:
            emb = await action(guild)
            await self._reply(interaction, emb=emb)
        except MusicError as e:
            await self._reply(interaction, emb=_err_embed(str(e)))
        except Exception as e:
            print(f"[!] music button error: {e}", flush=True)
            await self._reply(interaction, emb=_err_embed("Action fail ho gaya, dobara try karo."))

    async def _pause(self, interaction):
        async def act(g):
            p = self.music.get_player(g)
            if p is None or not getattr(p, "current", None):
                raise MusicError("Koi song play nahi ho raha.")
            if getattr(p, "paused", False):
                return await self.music.resume(g)
            return await self.music.pause(g)
        await self._run(interaction, act)

    async def _skip(self, interaction):
        await self._run(interaction, lambda g: self.music.skip(g))

    async def _stop(self, interaction):
        await self._run(interaction, lambda g: self.music.stop(g))

    async def _shuffle(self, interaction):
        await self._run(interaction, lambda g: self.music.shuffle(g))

    async def _loop(self, interaction):
        await self._run(interaction, lambda g: self.music.loop(g))

    async def _vol_down(self, interaction):
        await self._run(interaction, lambda g: self.music.change_volume(g, -10))

    async def _vol_up(self, interaction):
        await self._run(interaction, lambda g: self.music.change_volume(g, 10))

    async def _seek_fwd(self, interaction):
        await self._run(interaction, lambda g: self.music.seek(g, 10))

    async def _queue(self, interaction):
        try:
            emb = await self.music.queue(interaction.guild or self.guild)
            await self._reply(interaction, emb=emb)
        except MusicError as e:
            await self._reply(interaction, emb=_err_embed(str(e)))
        except Exception as e:
            await self._reply(interaction, emb=_err_embed(f"Queue error: {str(e)[:80]}"))

    async def _disconnect(self, interaction):
        await self._run(interaction, lambda g: self.music.disconnect(g))


def _member_voice(member: discord.Member) -> Optional[discord.VoiceChannel]:
    try:
        return member.voice.channel if member.voice else None
    except Exception:
        return None


def register_music_commands(tree: app_commands.CommandTree, music: MusicPlayer) -> None:
    async def _guard(interaction: discord.Interaction) -> Optional[discord.Guild]:
        if interaction.guild is None:
            try:
                await interaction.response.send_message("This command can only be used inside a server.", ephemeral=True)
            except Exception:
                pass
            return None
        return interaction.guild

    async def _defer(interaction: discord.Interaction, ephemeral: bool = True) -> None:
        try:
            if ephemeral:
                await interaction.response.defer(ephemeral=True)
            else:
                await interaction.response.defer()
        except Exception:
            pass

    async def _send(interaction: discord.Interaction, emb: discord.Embed, view=None, ephemeral: bool = True) -> None:
        try:
            await interaction.followup.send(
                embed=emb,
                view=view,
                ephemeral=ephemeral,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            pass

    @tree.command(name="play", description="Play a song or playlist in your voice channel")
    @app_commands.describe(query="Song name, YouTube link or playlist link")
    async def play_cmd(interaction: discord.Interaction, query: str):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction, ephemeral=False)
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        try:
            emb, view = await music.play(guild, member, query)
            await _send(interaction, emb, view=view, ephemeral=False)
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)), ephemeral=True)
        except Exception as e:
            print(f"[!] /play error: {e}", flush=True)
            await _send(interaction, _err_embed("Music play nahi ho paya. Thoda wait karke try karo."), ephemeral=True)

    @tree.command(name="pause", description="Pause the current song")
    async def pause_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.pause(guild))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="resume", description="Resume the paused song")
    async def resume_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.resume(guild))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="skip", description="Skip the current song")
    async def skip_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.skip(guild))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="stop", description="Stop music and clear the queue")
    async def stop_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.stop(guild))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="queue", description="Show the current music queue")
    async def queue_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction, ephemeral=False)
        try:
            await _send(interaction, await music.queue(guild), ephemeral=False)
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="nowplaying", description="Show the now playing music panel")
    async def nowplaying_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction, ephemeral=False)
        try:
            emb, view = await music.now_playing(guild)
            await _send(interaction, emb, view=view, ephemeral=False)
        except Exception as e:
            await _send(interaction, _err_embed(f"Now playing error: {str(e)[:80]}"))

    @tree.command(name="shuffle", description="Shuffle the upcoming queue")
    async def shuffle_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.shuffle(guild))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="loop", description="Set loop mode (off, track or queue)")
    @app_commands.choices(mode=[
        app_commands.Choice(name="Off", value="off"),
        app_commands.Choice(name="Track loop", value="track"),
        app_commands.Choice(name="Queue loop", value="queue"),
    ])
    async def loop_cmd(interaction: discord.Interaction, mode: Optional[app_commands.Choice[str]] = None):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.loop(guild, mode.value if mode else None))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="volume", description="Show or set the music volume (0-200)")
    @app_commands.describe(level="Volume percentage (0-200). Leave empty to view current volume.")
    async def volume_cmd(interaction: discord.Interaction, level: Optional[int] = None):
        guild = await _guard(interaction)
        if guild is None:
            return
        if level is not None:
            level = max(0, min(200, int(level)))
        await _defer(interaction)
        try:
            await _send(interaction, await music.volume(guild, level))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="seek", description="Seek forward or backward by seconds in the current song")
    @app_commands.describe(seconds="Seconds to move (positive = forward, negative = backward)")
    async def seek_cmd(interaction: discord.Interaction, seconds: int):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.seek(guild, seconds))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="disconnect", description="Disconnect the music bot from voice")
    async def disconnect_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        try:
            await _send(interaction, await music.disconnect(guild))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))

    @tree.command(name="join", description="Join your voice channel or the Chill VC lounge")
    async def join_cmd(interaction: discord.Interaction):
        guild = await _guard(interaction)
        if guild is None:
            return
        await _defer(interaction)
        member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
        try:
            await _send(interaction, await music.join(guild, member))
        except MusicError as e:
            await _send(interaction, _err_embed(str(e)))
        except Exception as e:
            print(f"[!] /join error: {e}", flush=True)
            await _send(interaction, _err_embed("Voice join nahi ho paya. Dobara try karo."))
