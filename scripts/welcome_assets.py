#!/usr/bin/env python3
"""Generate animated MCXSUPERX welcome banner/card GIFs and animated icons using Pillow."""
from __future__ import annotations

import io
import math
import os
import random
from PIL import Image, ImageDraw, ImageFont, ImageFilter

FONT_BOLD = os.environ.get("MCX_FONT_BOLD", "/data/user/0/z.zerocode/files/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")
FONT_COND = os.environ.get("MCX_FONT_COND", "/data/user/0/z.zerocode/files/usr/share/fonts/TTF/DejaVuSansCondensed-Bold.ttf")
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


def _load_logo_frames(size=128):
    try:
        im = Image.open(LOGO_PATH)
        frames = []
        n = min(20, getattr(im, "n_frames", 1))
        for i in range(n):
            im.seek(i)
            frames.append(im.convert("RGBA").resize((size, size), Image.LANCZOS))
        return frames
    except Exception:
        return []


def _circle_mask(size):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).ellipse((0, 0, size - 1, size - 1), fill=255)
    return m


def _bg(w, h, glow_color=(40, 130, 255)):
    """Deep blue radial-gradient background with faint city skyline (MineBots style)."""
    img = Image.new("RGB", (w, h), (5, 12, 36))
    px = img.load()
    cx, cy = w // 2, int(h * 0.34)
    maxd = math.hypot(w / 2, h / 2)
    for y in range(h):
        for x in range(0, w, 2):
            d = math.hypot(x - cx, (y - cy) * 1.25) / maxd
            t = max(0.0, 1.0 - d)
            t = t * t
            # vertical base gradient
            vy = y / max(1, h - 1)
            r = int(5 + 10 * vy + glow_color[0] * 0.28 * t)
            g = int(14 + 18 * vy + glow_color[1] * 0.32 * t)
            b = int(40 + 38 * vy + glow_color[2] * 0.36 * t)
            c = (min(255, r), min(255, g), min(255, b))
            px[x, y] = c
            if x + 1 < w:
                px[x + 1, y] = c
    d = ImageDraw.Draw(img, "RGBA")
    # subtle curved tech rings behind logo
    for k, alpha in ((1.9, 22), (1.45, 30), (1.05, 38)):
        rr = int(h * 0.52 * k)
        d.ellipse([cx - rr, cy - rr // 2, cx + rr, cy + rr // 2], outline=(90, 170, 255, alpha), width=2)
    # distant skyline (lighter blue silhouettes)
    random.seed(21)
    x = 0
    while x < w:
        bw = random.randint(22, 58)
        bh = random.randint(int(h * 0.10), int(h * 0.34))
        shade = random.randint(0, 10)
        d.rectangle([x, h - bh, x + bw, h], fill=(12 + shade, 34 + shade, 88 + shade, 255))
        for wy in range(h - bh + 7, h - 10, 13):
            for wx in range(x + 6, x + bw - 5, 11):
                if random.random() < 0.28:
                    d.rectangle([wx, wy, wx + 4, wy + 6], fill=(110, 190, 255, 120))
        x += bw + random.randint(1, 9)
    # bottom fade
    fade = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fade)
    for y in range(int(h * 0.72), h):
        a = int(150 * max(0.0, (y - h * 0.72) / (h * 0.28)) ** 1.6)
        fd.line([(0, y), (w, y)], fill=(3, 9, 28, a))
    img = Image.alpha_composite(img.convert("RGBA"), fade)
    return img


def _paste_logo(canvas, logo_frames, idx, cx, cy, size=104, ring=(90, 190, 255)):
    if logo_frames:
        fr = logo_frames[idx % len(logo_frames)]
        if fr.size != (size, size):
            fr = fr.resize((size, size), Image.LANCZOS)
        # glow halo
        halo = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo)
        r = size // 2 + 12
        hd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(50, 140, 255, 110))
        halo = halo.filter(ImageFilter.GaussianBlur(10))
        canvas.alpha_composite(halo)
        canvas.paste(fr, (cx - size // 2, cy - size // 2), _circle_mask(size))
    d = ImageDraw.Draw(canvas)
    r = size // 2 + 5
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*ring, 255), width=3)
    r2 = size // 2 + 1
    d.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], outline=(235, 248, 255, 230), width=3)
    # rotating highlight arc
    ang = (idx * 360 / 20) % 360
    ra = size // 2 + 7
    d.arc([cx - ra, cy - ra, cx + ra, cy + ra], ang, ang + 80, fill=(120, 225, 255, 255), width=3)


def _center_text(d, w, y, text, font, fill, stroke=None, stroke_w=0, anchor="la"):
    tw = d.textlength(text, font=font)
    x = (w - tw) / 2
    d.text((x, y), text, font=font, fill=fill, stroke_width=stroke_w, stroke_fill=stroke, anchor=anchor)


def _render_card(name: str, member_no, w: int, h: int, frames: int, duration: int,
                 logo_size: int, title_size: int, name_size: int, scale_label: bool = True):
    logo_frames = _load_logo_frames(logo_size)
    random.seed(11)
    stars = [(random.randint(0, w), random.randint(0, int(h * 0.7)),
              random.random() * 6.28, random.randint(1, 2)) for _ in range(60)]
    title_f = _font(FONT_COND, title_size)
    label_f = _font(FONT_BOLD, max(10, int(title_size * 0.30)))
    small_f = _font(FONT_BOLD, max(9, int(title_size * 0.27)))
    name_f = _font(FONT_BOLD, name_size)
    num_f = _font(FONT_BOLD, max(10, int(title_size * 0.29)))

    name = (name or "Member").strip()[:16]
    logo_cy = int(h * 0.19)
    label_y = int(h * 0.39)
    title_y = int(h * 0.46)
    box_y0 = int(h * 0.635)
    box_h = int(h * 0.155)
    num_y = int(h * 0.815)

    static_bg = _bg(w, h)
    out = []
    for i in range(frames):
        base = static_bg.copy()
        d = ImageDraw.Draw(base, "RGBA")

        # twinkling stars
        for sx, sy, ph, rr in stars:
            a = max(35, min(230, int(130 + 100 * math.sin(ph + i * 0.38))))
            d.ellipse([sx - rr, sy - rr, sx + rr, sy + rr], fill=(170, 225, 255, a))

        # sweeping light beam
        bx = int((i / frames) * (w + 260)) - 130
        beam = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(beam)
        bd.polygon([(bx, 0), (bx + 80, 0), (bx - 60, h), (bx - 140, h)], fill=(110, 190, 255, 22))
        base = Image.alpha_composite(base, beam)
        d = ImageDraw.Draw(base, "RGBA")

        # logo
        _paste_logo(base, logo_frames, i, w // 2, logo_cy, logo_size)
        d = ImageDraw.Draw(base, "RGBA")

        # "✦ NEW MEMBER ARRIVED ✦"
        _center_text(d, w, label_y, "✦  NEW MEMBER ARRIVED  ✦", label_f, (105, 205, 255, 255))

        # main title with slight shadow/glow
        title = "WELCOME TO MCXSUPERX"
        _center_text(d, w, title_y + 2, title, title_f, (5, 16, 46, 220))
        _center_text(d, w, title_y, title, title_f, (255, 255, 255, 255))
        # accent underline
        line_w = int(w * 0.42) + int(14 * math.sin(i * 0.45))
        ly = int(title_y + title_size * 1.17)
        d.line([((w - line_w) / 2, ly), ((w + line_w) / 2, ly)], fill=(95, 195, 255, 190), width=2)

        # name box (small section)
        box_w = max(int(w * 0.40), int(d.textlength(name, font=name_f) + w * 0.16))
        box_w = min(box_w, int(w * 0.82))
        x0 = (w - box_w) // 2
        pulse = int(70 + 45 * math.sin(i / frames * 2 * math.pi))
        # outer glow
        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.rounded_rectangle([x0 - 3, box_y0 - 3, x0 + box_w + 3, box_y0 + box_h + 3],
                             radius=10, fill=(60, 160, 255, pulse))
        glow = glow.filter(ImageFilter.GaussianBlur(8))
        base = Image.alpha_composite(base, glow)
        d = ImageDraw.Draw(base, "RGBA")
        d.rounded_rectangle([x0, box_y0, x0 + box_w, box_y0 + box_h], radius=9,
                            fill=(7, 23, 66, 225), outline=(90, 195, 255, 255), width=2)
        # inner top highlight line
        d.line([(x0 + 14, box_y0 + 3), (x0 + box_w - 14, box_y0 + 3)], fill=(180, 235, 255, 90), width=1)
        tw = d.textlength(name, font=name_f)
        d.text(((w - tw) / 2, box_y0 + (box_h - name_size) / 2 - 1), name, font=name_f, fill=(150, 232, 255, 255))

        # member number
        if member_no is not None:
            num_txt = f"MEMBER  #{member_no}"
        else:
            num_txt = "MEMBER"
        _center_text(d, w, num_y, num_txt, num_f, (210, 238, 255, 235))

        if scale_label:
            _center_text(d, w, int(h * 0.895), "MINECRAFT  •  VIDEOS  •  STREAMS  •  SMP",
                         small_f, (120, 175, 235, 200))

        out.append(base.convert("RGB"))
    q = [f.quantize(colors=128, method=Image.FASTOCTREE, dither=Image.NONE) for f in out]
    buf = io.BytesIO()
    q[0].save(buf, format="GIF", save_all=True, append_images=q[1:], duration=duration, loop=0,
              optimize=True, disposal=1)
    buf.seek(0)
    return buf


def generate_banner_gif(path=BANNER_PATH, frames=20, w=W, h=H):
    """Pinned preview banner with placeholder name section."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    buf = _render_card("YOUR NAME", 17, w, h, frames, 85,
                       logo_size=120, title_size=46, name_size=30)
    with open(path, "wb") as f:
        f.write(buf.getvalue())
    return path


def make_welcome_card(username: str, member_no: int | None = None) -> io.BytesIO:
    """Dynamic animated welcome card with the joining user's name + member number."""
    return _render_card(username, member_no, 700, 290, 18, 75,
                        logo_size=88, title_size=35, name_size=23)


if __name__ == "__main__":
    path = generate_banner_gif()
    print("banner:", path, os.path.getsize(path) // 1024, "KB")
    card = make_welcome_card("RockSky1", 17)
    print("card bytes:", len(card.getvalue()), "OK" if card.getvalue()[:3] == b"GIF" else "BAD")
    open("/data/user/0/z.zerocode/files/usr/tmp/opencode/welcome_card_preview.gif", "wb").write(card.getvalue())
