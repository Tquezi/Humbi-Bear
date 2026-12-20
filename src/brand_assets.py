"""
brand_assets.py
---------------
Baeren-Avatar, Schrift und die Intro-/Outro-Karten im Kanal-Design.
Der Avatar kommt aus assets/brand/bear.png (Profilbild des Kanals).
Fehlt die Datei, wird ein einfacher Platzhalter-Baer gezeichnet.
"""

import math

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import resolve


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def font(settings: dict, size: int) -> ImageFont.FreeTypeFont:
    # Poppins wird im GitHub-Workflow geladen; lokal gibt es Ersatzschriften
    candidates = [str(resolve(settings["brand"]["font"])),
                  "DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"]
    for cand in candidates:
        try:
            return ImageFont.truetype(cand, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _placeholder_bear(size: int, settings: dict) -> Image.Image:
    c = settings["brand"]["colors"]
    brown, dark = hex_rgb(c["brown"]), hex_rgb(c["dark_brown"])
    yellow, peach = hex_rgb(c["yellow"]), hex_rgb(c["peach"])
    s = size
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([s * .12, s * .10, s * .36, s * .34], fill=brown)        # Ohren
    d.ellipse([s * .64, s * .10, s * .88, s * .34], fill=brown)
    d.ellipse([s * .17, s * .15, s * .31, s * .29], fill=peach)
    d.ellipse([s * .69, s * .15, s * .83, s * .29], fill=peach)
    d.ellipse([s * .16, s * .18, s * .84, s * .86], fill=brown)        # Kopf
    d.ellipse([s * .36, s * .52, s * .64, s * .76], fill=(238, 214, 186))
    d.ellipse([s * .33, s * .40, s * .41, s * .50], fill=dark)         # Augen
    d.ellipse([s * .59, s * .40, s * .67, s * .50], fill=dark)
    d.ellipse([s * .45, s * .54, s * .55, s * .61], fill=dark)         # Nase
    d.arc([s * .43, s * .58, s * .57, s * .69], 20, 160, fill=dark,
          width=max(2, s // 60))
    d.ellipse([s * .24, s * .54, s * .32, s * .60], fill=(255, 170, 170))
    d.ellipse([s * .68, s * .54, s * .76, s * .60], fill=(255, 170, 170))
    d.arc([s * .10, s * .08, s * .90, s * .70], 180, 360, fill=yellow,
          width=max(4, s // 18))                                      # Kopfhoerer
    d.rounded_rectangle([s * .04, s * .38, s * .20, s * .66], s // 20,
                        fill=yellow)
    d.rounded_rectangle([s * .80, s * .38, s * .96, s * .66], s // 20,
                        fill=yellow)
    return im


def avatar(settings: dict, size: int, ring: int = 0) -> Image.Image:
    """Runder Baeren-Avatar (RGBA) mit optionalem weissem Ring."""
    path = resolve(settings["brand"]["bear_avatar"])
    if not path.exists():
        brand_dir = resolve("assets/brand")
        cands = sorted(p for p in brand_dir.glob("*")
                       if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                       and "banner" not in p.name.lower())
        path = cands[0] if cands else None

    inner = size - 2 * ring
    if path:
        src = Image.open(path).convert("RGBA")
        # durchsichtige Raender abschneiden (Profilbild ist oft rund)
        bbox = src.getchannel("A").getbbox()
        if bbox:
            src = src.crop(bbox)
        side = min(src.size)
        left = (src.width - side) // 2
        top = (src.height - side) // 2
        src = src.crop((left, top, left + side, top + side))
        src = src.resize((inner, inner), Image.LANCZOS)
        mask = Image.new("L", (inner, inner), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, inner - 1, inner - 1], fill=255)
        bg = Image.new("RGBA", (inner, inner),
                       hex_rgb(settings["brand"]["colors"]["cream"]) + (255,))
        bg.alpha_composite(src)
        bg.putalpha(mask)
        face = bg
    else:
        face = _placeholder_bear(inner, settings)

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if ring:
        d = ImageDraw.Draw(out)
        d.ellipse([0, 0, size - 1, size - 1], fill=(255, 255, 255, 255))
    out.alpha_composite(face, (ring, ring))
    return out


def _draw_text_center(img: Image.Image, text: str, fnt, y: int,
                      fill, outline, stroke: int, max_w: int) -> int:
    d = ImageDraw.Draw(img)
    words, lines, cur = text.split(), [], ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if d.textlength(trial, font=fnt) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    line_h = int(fnt.size * 1.15)
    for line in lines:
        w = d.textlength(line, font=fnt)
        d.text(((img.width - w) / 2, y), line, font=fnt, fill=fill,
               stroke_width=stroke, stroke_fill=outline)
        y += line_h
    return y


def card_background(settings: dict, w: int, h: int, seed: int = 0) -> Image.Image:
    c = settings["brand"]["colors"]
    top, bottom = hex_rgb(c["yellow"]), hex_rgb(c["cream"])
    grad = Image.new("RGB", (1, 256))
    for y in range(256):
        t = y / 255
        grad.putpixel((0, y), tuple(int(top[i] * (1 - t) + bottom[i] * t)
                                    for i in range(3)))
    bg = grad.resize((w, h), Image.BICUBIC).convert("RGBA")
    # weiche Punkte in Pastellfarben
    dots = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(dots)
    palette = [c["mint"], c["sky"], c["peach"], "#FFFFFF"]
    for k in range(18):
        x = (math.sin(k * 12.9898 + seed) * 43758.5453) % 1 * w
        y = (math.sin(k * 78.233 + seed) * 12345.678) % 1 * h
        r = (0.03 + ((k * 37) % 10) / 160) * h
        col = hex_rgb(palette[k % len(palette)]) + (150,)
        d.ellipse([x - r, y - r, x + r, y + r], fill=col)
    dots = dots.filter(ImageFilter.GaussianBlur(h / 200))
    bg.alpha_composite(dots)
    return bg


def make_card(settings: dict, w: int, h: int, kind: str,
              song_title: str) -> tuple[Image.Image, Image.Image, tuple]:
    """
    Gibt (Hintergrund mit Text, Avatar-Sprite, Avatar-Mittelpunkt) zurueck.
    Der Renderer laesst den Avatar sanft huepfen.
    """
    brand = settings["brand"]
    c = brand["colors"]
    bg = card_background(settings, w, h, seed=1 if kind == "intro" else 2)
    av_size = int(h * 0.46)
    sprite = avatar(settings, av_size, ring=max(4, av_size // 30))
    shadow = Image.new("RGBA", bg.size, (0, 0, 0, 0))
    cx, cy = w // 2, int(h * 0.36)
    ImageDraw.Draw(shadow).ellipse(
        [cx - av_size * 0.32, cy + av_size * 0.50,
         cx + av_size * 0.32, cy + av_size * 0.58], fill=(92, 58, 30, 60))
    bg.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(h / 120)))

    big = font(settings, int(h * 0.085))
    small = font(settings, int(h * 0.055))
    white = (255, 255, 255)
    dark = hex_rgb(c["dark_brown"])
    y = int(h * 0.66)
    if kind == "intro":
        y = _draw_text_center(bg, brand["intro_text"], big, y, white, dark,
                              max(3, h // 140), int(w * 0.9))
        _draw_text_center(bg, song_title, small, y + int(h * 0.01), dark,
                          white, max(2, h // 220), int(w * 0.86))
    else:
        y = _draw_text_center(bg, brand["outro_text"], big, y, white, dark,
                              max(3, h // 140), int(w * 0.9))
        _draw_text_center(bg, brand["channel_name"], small,
                          y + int(h * 0.01), dark, white, max(2, h // 220),
                          int(w * 0.86))
    return bg.convert("RGB"), sprite, (cx, cy)
