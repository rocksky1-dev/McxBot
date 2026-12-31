#!/usr/bin/env python3
"""
Upload curated emojis from the emojigg zip + Allure Emoji Pack zip into Discord.

- Compresses GIFs/PNGs under Discord's 256 KB emoji limit with Pillow.
- Slices 8x8 Allure glyphs from default.json and upscales them to 64x64 PNG.
- Uploads up to the guild's 50-emoji limit (existing custom emojis should be removed first).

Usage:
  DISCORD_BOT_TOKEN=... python3 scripts/discord_upload_emoji_packs.py \
      --guild-id 1588073372632350734 \
      --emojigg /path/emojigg-emojis.zip \
      --allure "/path/Allure Emoji Pack.zip"
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import zipfile

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from discord_server_setup import DiscordAPI, DiscordAPIError  # noqa: E402

MAX_BYTES = 250 * 1024
UPLOADS_DIR = "/data/user/0/z.zerocode/files/home/.antigem/uploads"
DEFAULT_EMOJIGG_ZIP = os.environ.get(
    "EMOJIGG_ZIP", UPLOADS_DIR + "/f39098a0662a495c/emojigg-emojis.zip")
DEFAULT_ALLURE_ZIP = os.environ.get(
    "ALLURE_ZIP", UPLOADS_DIR + "/c3f0cb82a0074f5e/§b§lAllure Emoji Pack§r§0.zip")

# filename inside emojigg zip -> emoji name
EMOJIGG_STATIC = {
    "7545-minecraft-heart.png": "mc_heart",
    "4983-pepe-diamond-sword.png": "pepe_diamond",
    "96534-mc-icon.png": "mc_icon",
    "9043-hide-the-pain-dream.png": "hide_pain",
    "7840-pepe-netherite-sword.png": "pepe_netherite",
    "1491-minecraft.png": "minecraft",
    "7803-minecraft-dogo.png": "mc_dogo",
    "1493-minecraft-hearthardcore.png": "mc_hardcore",
    "2068-minecraft-deny.png": "mc_deny",
    "6039-diamond-sword.png": "diamond_sword",
    "5521-totemofundying.png": "totem",
    "8750-minecraft-irongolem.png": "iron_golem",
    "3694-minecraft-dab.png": "mc_dab",
    "7993-enderpearl.png": "ender_pearl",
    "16469-diamond.png": "diamond",
}

EMOJIGG_ANIMATED = {
    "1528-pepe-enchanted-diamond-sword.gif": "pepe_ench_dia",
    "7982-rainbow-minecraft-parrot-dances.gif": "parrot_rainbow",
    "7171-minecraft-sheep-spinning.gif": "sheep_spin",
    "8163-stevegotcake.gif": "steve_cake",
    "1092-pepe-enchanted-netherite-sword.gif": "pepe_ench_netherite",
    "1852-notchapple.gif": "notch_apple",
    "8048-minecraftheartrainbow.gif": "heart_rainbow",
    "8930-axolotl.gif": "axolotl",
    "9420-mcbeespin.gif": "bee_spin",
    "3425-warden.gif": "warden",
    "1392-pikachu-minecraft.gif": "pikachu_mc",
    "707668-stevespam.gif": "steve_spam",
    "4407-pepega-sleep.gif": "pepe_sleep",
    "2695-dyn-stevedance.gif": "steve_dance",
    "8219-pepemcboat.gif": "pepe_boat",
    "8969-parrotvibe.gif": "parrot_vibe",
    "7333-parrotdance.gif": "parrot_dance",
    "2406-minecraft-animated-frog.gif": "mc_frog",
    "2908-mc-dying.gif": "mc_dying",
}

# Allure glyph char -> emoji name (8x8 pixel-art unicode emojis)
ALLURE_PICKS = {
    "😂": "al_laugh",
    "🥰": "al_love",
    "😎": "al_cool",
    "😭": "al_cry",
    "😱": "al_scream",
    "💀": "al_skull",
    "🤡": "al_clown",
    "👻": "al_ghost",
    "😺": "al_cat",
    "❤": "al_heart",
    "👍": "al_thumb",
    "💪": "al_flex",
    "🏆": "al_trophy",
    "🎉": "al_party",
    "🎁": "al_gift",
    "✨": "al_sparkles",
}


def square(img: Image.Image, size: int = 128) -> Image.Image:
    img = img.convert("RGBA")
    w, h = img.size
    scale = min(size / w, size / h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    resized = img.resize((nw, nh), Image.LANCZOS if img.width > size else Image.NEAREST)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2), resized)
    return canvas


def prep_png(data: bytes) -> bytes:
    img = Image.open(io.BytesIO(data))
    img = square(img, 128)
    for size, colors in ((128, 256), (112, 128), (96, 64), (64, 64)):
        im = square(Image.open(io.BytesIO(data)), size)
        if im.mode == "RGBA":
            im = im.quantize(colors=colors, method=Image.FASTOCTREE)
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        if buf.tell() <= MAX_BYTES:
            return buf.getvalue()
    return buf.getvalue()


def _gif_bytes(frames, duration):
    buf = io.BytesIO()
    frames[0].save(
        buf, format="GIF", save_all=True, append_images=frames[1:],
        duration=duration, loop=0, disposal=2, optimize=True,
    )
    return buf.getvalue()


def prep_gif(data: bytes) -> bytes:
    src = Image.open(io.BytesIO(data))
    n = getattr(src, "n_frames", 1)
    duration = src.info.get("duration", 80)
    if not isinstance(duration, int) or duration <= 0:
        duration = 80
    attempts = [
        (112, 16, 64, 90),
        (96, 12, 64, 110),
        (80, 10, 32, 130),
        (64, 8, 32, 150),
        (48, 6, 16, 170),
    ]
    best = None
    for size, max_frames, colors, dur in attempts:
        step = max(1, n // max_frames)
        indices = list(range(0, n, step))[:max_frames]
        out = []
        for idx in indices:
            src.seek(idx)
            fr = src.convert("RGBA")
            w, h = fr.size
            scale = min(size / w, size / h)
            nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
            resized = fr.resize((nw, nh), Image.BILINEAR)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            canvas.paste(resized, ((size - nw) // 2, (size - nh) // 2), resized)
            out.append(canvas.quantize(colors=colors, method=Image.FASTOCTREE))
        b = _gif_bytes(out, max(duration, dur))
        if len(b) <= MAX_BYTES:
            return b
        best = b
    return best


def load_allure_glyphs(path: str) -> dict:
    """Slice selected unicode glyphs from the Allure resource pack (8x8 -> 64x64 PNG)."""
    out = {}
    with zipfile.ZipFile(path) as z:
        font = json.loads(z.read("assets/minecraft/font/default.json"))
        char_map = {}
        for prov in font.get("providers", []):
            if prov.get("type") != "bitmap":
                continue
            fname = prov["file"].split("/")[-1]
            chars = "".join(prov.get("chars", []))
            for idx, ch in enumerate(chars):
                char_map[ch] = (fname, idx)
        for ch, name in ALLURE_PICKS.items():
            if ch not in char_map:
                print(f"[!] Allure glyph missing for {ch!r} ({name})")
                continue
            fname, idx = char_map[ch]
            img_path = "assets/minecraft/textures/font/" + fname
            sheet = Image.open(io.BytesIO(z.read(img_path))).convert("RGBA")
            cell = sheet.crop((idx * 8, 0, idx * 8 + 8, 8))
            big = cell.resize((64, 64), Image.NEAREST)
            buf = io.BytesIO()
            big.save(buf, format="PNG", optimize=True)
            out[name] = buf.getvalue()
    return out


def upload(api: DiscordAPI, guild_id: str, name: str, data: bytes, animated: bool):
    mime = "image/gif" if animated else "image/png"
    payload = {
        "name": name,
        "image": f"data:{mime};base64," + base64.b64encode(data).decode("ascii"),
    }
    created = api.request("POST", f"/guilds/{guild_id}/emojis", payload)
    print(f"[+] :{name}: uploaded ({len(data)//1024} KB, {'animated' if animated else 'static'})")
    return created["id"]


def upload_pack(api: DiscordAPI, guild_id: str, kinds=("animated", "static"), allure=True,
                emojigg_zip=None, allure_zip=None, progress=None, limit=50) -> dict:
    """Upload selected emoji packs, skipping existing ones and respecting the limit.

    Returns {"uploaded": [...], "skipped": [...], "failed": [...], "total": n, "limit": limit}
    """
    emojigg_zip = emojigg_zip or DEFAULT_EMOJIGG_ZIP
    allure_zip = allure_zip or DEFAULT_ALLURE_ZIP
    result = {"uploaded": [], "skipped": [], "failed": [], "total": 0, "limit": limit}

    existing = api.request("GET", f"/guilds/{guild_id}/emojis") or []
    by_name = {e["name"]: e for e in existing}
    count = len(existing)

    def add(name, data, animated):
        nonlocal count
        if name in by_name:
            result["skipped"].append(name)
            return
        if count >= limit:
            result["skipped"].append(name)
            return
        try:
            eid = upload(api, guild_id, name, data, animated)
            by_name[name] = {"id": eid, "animated": animated}
            count += 1
            result["uploaded"].append(name)
            if progress:
                progress(f"uploaded :{name}: ({count}/{limit})")
        except DiscordAPIError as e:
            result["failed"].append(name)
            print(f"[!] :{name}: failed HTTP {e.status} {e.body[:120]}")
            if progress:
                progress(f"failed :{name}: {e.status}")

    if os.path.exists(emojigg_zip):
        with zipfile.ZipFile(emojigg_zip) as z:
            names = set(z.namelist())
            if "animated" in kinds:
                for fn, ename in EMOJIGG_ANIMATED.items():
                    if fn not in names:
                        continue
                    add(ename, prep_gif(z.read(fn)), True)
            if "static" in kinds:
                for fn, ename in EMOJIGG_STATIC.items():
                    if fn not in names:
                        continue
                    add(ename, prep_png(z.read(fn)), False)
    elif kinds:
        print(f"[!] emojigg zip not found: {emojigg_zip}")

    if allure and os.path.exists(allure_zip):
        for ename, data in load_allure_glyphs(allure_zip).items():
            add(ename, data, False)
    elif allure:
        print(f"[!] allure zip not found: {allure_zip}")

    result["total"] = count
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--guild-id", required=True)
    ap.add_argument("--emojigg", default=DEFAULT_EMOJIGG_ZIP)
    ap.add_argument("--allure", default=DEFAULT_ALLURE_ZIP)
    ap.add_argument("--token", default=os.environ.get("DISCORD_BOT_TOKEN", ""))
    args = ap.parse_args()
    api = DiscordAPI(args.token)

    existing = api.request("GET", f"/guilds/{args.guild_id}/emojis") or []
    count = len(existing)
    uploaded = 0
    by_name = {e["name"]: e for e in existing}

    def add(name, data, animated):
        nonlocal count, uploaded
        if name in by_name:
            print(f"[=] :{name}: already exists")
            return
        if count >= 50:
            print(f"[!] Emoji limit 50 reached, skipping :{name}:")
            return
        try:
            eid = upload(api, args.guild_id, name, data, animated)
            by_name[name] = {"id": eid, "animated": animated}
            count += 1
            uploaded += 1
        except DiscordAPIError as e:
            print(f"[!] :{name}: failed HTTP {e.status} {e.body[:140]}")

    with zipfile.ZipFile(args.emojigg) as z:
        names = set(z.namelist())
        for fn, emoji_name in EMOJIGG_ANIMATED.items():
            if fn not in names:
                print(f"[!] missing in emojigg zip: {fn}")
                continue
            data = prep_gif(z.read(fn))
            if len(data) > 256 * 1024:
                print(f"[!] :{emoji_name}: still too large ({len(data)} bytes), skip")
                continue
            add(emoji_name, data, True)
        for fn, emoji_name in EMOJIGG_STATIC.items():
            if fn not in names:
                print(f"[!] missing in emojigg zip: {fn}")
                continue
            data = prep_png(z.read(fn))
            add(emoji_name, data, False)

    for name, data in load_allure_glyphs(args.allure).items():
        add(name, data, False)

    print(f"\nDone. Uploaded {uploaded} new emojis. Total in server: {count}/50")


if __name__ == "__main__":
    main()
