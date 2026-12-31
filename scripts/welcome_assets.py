#!/usr/bin/env python3
"""Generate animated MCXSUPERX welcome banner/card GIFs and animated icons using Pillow."""
from __future__ import annotations

import io
import math
import os
import random
from PIL import Image, ImageDraw, ImageFont, ImageFilter

FONT_BOLD = os.environ.get("MCX_FONT_BOLD", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
FONT_COND = os.environ.get("MCX_FONT_COND", "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf")
LOGO_PATH = os.environ.get("MCX_LOGO_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "logo.gif"))
ASSET_DIR = os.path.dirname(os.path.abspath(__file__)) + "/assets"
BANNER_PATH = ASSET_DIR + "/welcome_banner.gif"

W, H = 880, 360


def _font(path, size):
    for candidate in (path,
                      "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                      "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
                      "/system/fonts/Roboto-Bold.ttf"):
        try:
            return ImageFont.truetype(candidate, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _load_logo_frames():
    try:
        im = Image.open(LOGO_PATH)
        frames = []
        for i in range(min(16, getattr(im, "n_frames", 1))):
            im.seek(i)
            frames.append(im.convert("RGBA").resize((150, 150), Image.LANCZOS))
        return frames
    except Exception:
        return []


def _circle_mask(size):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).ellipse((0, 0, size - 1, size - 1), fill=255)
    return m


def _bg(w, h):
    """Dark blue techno gradient with subtle building shapes."""
    img = Image.new("RGB", (w, h), (6, 12, 36))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(8 + 14 * t)
        g = int(18 + 22 * t)
        b = int(52 + 58 * t)
        d.line([(0, y), (w, y)], fill=(r, g, b))
    # distant skyline
    random.seed(7)
    x = 0
    while x < w:
        bw = random.randint(26, 64)
        bh = random.randint(30, 110)
        d.rectangle([x, h - bh, x + bw, h], fill=(10 + random.randint(0, 10), 25, 70))
        for wy in range(h - bh + 8, h - 8, 14):
            for wx in range(x + 6, x + bw - 6, 12):
                if random.random() < 0.35:
                    d.rectangle([wx, wy, wx + 4, wy + 6], fill=(40, 90, 160))
        x += bw + random.randint(2, 12)
    return img


def _paste_logo(canvas, logo_frames, idx, cx, cy, size=150, border=(70, 170, 255)):
    d = ImageDraw.Draw(canvas)
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([cx - size // 2 - 10, cy - size // 2 - 10, cx + size // 2 + 10, cy + size // 2 + 10],
               outline=(60, 150, 255, 160), width=6)
    glow = glow.filter(ImageFilter.GaussianBlur(6))
    canvas.alpha_composite(glow) if canvas.mode == "RGBA" else canvas.paste(glow, (0, 0), glow)
    if logo_frames:
        fr = logo_frames[idx % len(logo_frames)]
        if fr.size != (size, size):
            fr = fr.resize((size, size), Image.LANCZOS)
        mask = _circle_mask(size)
        canvas.paste(fr, (cx - size // 2, cy - size // 2), mask)
    d.ellipse([cx - size // 2, cy - size // 2, cx + size // 2, cy + size // 2],
              outline=border, width=4)


def generate_banner_gif(path=BANNER_PATH, frames=24, w=W, h=H):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    logo_frames = _load_logo_frames()
    random.seed(11)
    stars = [(random.randint(0, w), random.randint(0, h), random.random() * 6.28, random.randint(1, 2))
             for _ in range(70)]
    title_f = _font(FONT_COND, 46)
    sub_f = _font(FONT_BOLD, 15)
    small_f = _font(FONT_BOLD, 12)
    out = []
    for i in range(frames):
        base = _bg(w, h).convert("RGBA")
        d = ImageDraw.Draw(base)
        # twinkling stars
        for sx, sy, ph, r in stars:
            a = int(120 + 110 * math.sin(ph + i * 0.35))
            a = max(20, min(255, a))
            d.ellipse([sx - r, sy - r, sx + r, sy + r], fill=(150, 220, 255, a))
        # moving light beam
        bx = int((i / frames) * (w + 220)) - 110
        beam = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(beam)
        bd.polygon([(bx, 0), (bx + 70, 0), (bx - 40, h), (bx - 110, h)], fill=(80, 160, 255, 26))
        base = Image.alpha_composite(base, beam)
        d = ImageDraw.Draw(base)
        # logo with rotating outer ring
        cx, cy = w // 2, 108
        _paste_logo(base, logo_frames, i, cx, cy, 140)
        # arc highlight rotating
        ang = (i * 360 / frames) % 360
        d.arc([cx - 82, cy - 82, cx + 82, cy + 82], ang, ang + 70, fill=(90, 200, 255), width=3)
        # texts
        def center_text(y, text, font, fill, stroke=None):
            tw = d.textlength(text, font=font)
            d.text(((w - tw) / 2, y), text, font=font, fill=fill, stroke_width=2 if stroke else 0, stroke_fill=stroke)
        center_text(196, "✦  NEW MEMBER ARRIVED  ✦", small_f, (120, 210, 255))
        center_text(222, "WELCOME TO MCXSUPERX", title_f, (255, 255, 255), (10, 30, 80))
        # underline glow
        uw = 360 + int(30 * math.sin(i * 0.4))
        d.line([((w - uw) / 2, 300), ((w + uw) / 2, 300)], fill=(80, 200, 255), width=3)
        center_text(310, "Minecraft Videos • Streams • Memes • SMP", small_f, (205, 225, 255))
        center_text(334, "Made by RockSky1", small_f, (255, 215, 90))
        out.append(base.convert("RGB"))
    # quantize + save
    q = [f.quantize(colors=128, method=Image.FASTOCTREE, dither=Image.NONE) for f in out]
    q[0].save(path, save_all=True, append_images=q[1:], duration=90, loop=0, optimize=True, disposal=1)
    return path


def make_welcome_card(username: str, member_no: int | None = None) -> io.BytesIO:
    """Dynamic animated welcome card with the joining user's name."""
    logo_frames = _load_logo_frames()
    w, h, n = 640, 280, 16
    random.seed(5)
    stars = [(random.randint(0, w), random.randint(0, h), random.random() * 6.28) for _ in range(40)]
    name_f = _font(FONT_COND, 34)
    small_f = _font(FONT_BOLD, 12)
    mid_f = _font(FONT_BOLD, 17)
    out = []
    name = (username or "Member")[:18]
    for i in range(n):
        base = _bg(w, h).convert("RGBA")
        d = ImageDraw.Draw(base)
        for sx, sy, ph in stars:
            a = max(30, min(255, int(130 + 110 * math.sin(ph + i * 0.4))))
            d.ellipse([sx - 1, sy - 1, sx + 1, sy + 1], fill=(160, 220, 255, a))
        _paste_logo(base, logo_frames, i, w // 2, 66, 86)
        def center_text(y, text, font, fill, stroke=None):
            tw = d.textlength(text, font=font)
            d.text(((w - tw) / 2, y), text, font=font, fill=fill, stroke_width=2 if stroke else 0, stroke_fill=stroke)
        center_text(122, "✦  NEW MEMBER ARRIVED  ✦", small_f, (120, 210, 255))
        center_text(148, "WELCOME TO MCXSUPERX", name_f, (255, 255, 255), (10, 30, 80))
        # name box
        box_w = max(260, int(d.textlength(name, font=mid_f)) + 70)
        x0 = (w - box_w) // 2
        glow = int(120 + 80 * math.sin(i * 0.5))
        d.rounded_rectangle([x0, 204, x0 + box_w, 244], radius=8, outline=(60, 170, 255), width=2,
                            fill=(8, 22, 62))
        tw = d.textlength(name, font=mid_f)
        d.text(((w - tw) / 2, 214), name, font=mid_f, fill=(140, 225, 255))
        if member_no:
            t = f"Member #{member_no}  •  Made by RockSky1"
        else:
            t = "Made by RockSky1"
        center_text(252, t, small_f, (200, 220, 255))
        out.append(base.convert("RGB"))
    q = [f.quantize(colors=96, method=Image.FASTOCTREE, dither=Image.NONE) for f in out]
    buf = io.BytesIO()
    q[0].save(buf, format="GIF", save_all=True, append_images=q[1:], duration=80, loop=0, optimize=True, disposal=1)
    buf.seek(0)
    return buf


if __name__ == "__main__":
    path = generate_banner_gif()
    print("banner:", path, os.path.getsize(path) // 1024, "KB")
    card = make_welcome_card("RockSky1", 23)
    print("card bytes:", len(card.getvalue()), "OK" if card.getvalue()[:3] == b"GIF" else "BAD")
