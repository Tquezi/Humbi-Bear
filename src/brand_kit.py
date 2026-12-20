"""
brand_kit.py
------------
Erzeugt Vorschlaege fuer Profilbild und Kanalbanner im gleichen Stil wie
die Videobilder (gleiches Bildmodell, gleiches Referenzbild, gleiche
Baeren-Beschreibung). So sieht der Baer auf dem Kanal genauso aus wie in
den Videos.

Ergebnis in assets/brand/candidates/:
  profil_1.png .. profil_3.png   Profilbild-Vorschlaege (1024x1024)
  banner_A.jpg, banner_B.jpg     Banner-Vorschlaege (2560x1440)
  figur.png                      Baer freigestellt (fuer den Banner)
  vorschau.jpg                   Uebersicht zum Auswaehlen
"""

import base64
import io
import os
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter

from .brand_assets import font, hex_rgb
from .config import resolve
from .image_generator import _prepare_reference, reference_images

API_BASE = "https://api.openai.com/v1/images"
OUT_DIR = resolve("assets/brand/candidates")

# YouTube-Banner: 2560x1440, auf allen Geraeten sichtbar ist nur die Mitte
BANNER_W, BANNER_H = 2560, 1440
SAFE = (507, 508, 2053, 931)          # 1546 x 423


# --------------------------------------------------------------------------
# Bildanfragen
# --------------------------------------------------------------------------

def _request(prompt: str, settings: dict, size: str, refs: list[Path],
             background: str | None = None) -> Image.Image:
    cfg = settings["brand_kit"]
    if str(cfg.get("provider", "openai")).lower() == "gemini":
        from . import gemini_image as gi
        if background == "transparent":
            raise RuntimeError("Gemini: kein transparenter Hintergrund")
        return gi.generate_image(prompt, refs, cfg["model"],
                                 gi.aspect_for_size(size)).convert("RGBA")
    key = os.environ.get("IMAGE_API_KEY", "")
    if not key:
        raise RuntimeError("IMAGE_API_KEY ist nicht gesetzt.")
    headers = {"Authorization": f"Bearer {key}"}
    data = {"model": cfg["model"], "prompt": prompt, "size": size,
            "quality": cfg["quality"], "n": "1"}
    if background:
        data["background"] = background
        data["output_format"] = "png"
    for attempt in range(3):
        if refs:
            files = [("image[]", (f"ref_{i}.png",
                                  _prepare_reference(p, settings), "image/png"))
                     for i, p in enumerate(refs)]
            resp = requests.post(f"{API_BASE}/edits", headers=headers,
                                 files=files, data=data, timeout=300)
        else:
            resp = requests.post(f"{API_BASE}/generations", headers=headers,
                                 json={**data, "n": 1}, timeout=300)
        if resp.status_code == 200:
            raw = base64.b64decode(resp.json()["data"][0]["b64_json"])
            return Image.open(io.BytesIO(raw)).convert("RGBA")
        if resp.status_code == 400 or attempt == 2:
            raise RuntimeError(f"Bild fehlgeschlagen ({resp.status_code}): "
                               f"{resp.text[:300]}")
        print(f"  Versuch {attempt + 1} fehlgeschlagen ({resp.status_code}), "
              "neuer Versuch...")
        time.sleep(8 * (attempt + 1))
    raise RuntimeError("Bild fehlgeschlagen.")


def _who(settings: dict, has_refs: bool) -> str:
    mascot = settings["brand"]["mascot"]
    if has_refs:
        return ("The character is the bear from the reference image(s). Keep "
                "his face, fur colour, proportions and headphones exactly the "
                f"same ({mascot}).")
    return f"The character is {mascot}."


def _style(settings: dict) -> str:
    return (f"Style: {settings['brand']['style']}. Child-friendly, warm and "
            "cheerful. No text, no letters, no numbers, no logos, no "
            "watermark, no border.")


PROFILE_IDEAS = [
    "Close-up portrait: head and upper body, facing the viewer with a big "
    "happy smile and sparkling eyes. Plain soft pastel yellow (#FFE58A) "
    "background with a gentle lighter glow behind him and two or three tiny "
    "music notes.",
    "Close-up portrait: head and upper body, smiling and waving one paw "
    "hello. Plain soft sky-blue (#BEE3F8) background with two small fluffy "
    "white clouds.",
    "Close-up portrait: head and upper body, eyes happily closed, one paw "
    "on a headphone cup, swaying to music, a few small colourful music notes "
    "floating around him. Plain soft mint (#BFE8D0) background.",
]

BANNER_SCENES = [
    "Wide panoramic landscape for a YouTube channel banner: soft rolling "
    "pastel-green hills with a few round trees and small flowers, a bright "
    "warm pastel-yellow sky with fluffy clouds and a gentle smiling sun, "
    "small floating music notes.",
    "Wide panoramic landscape for a YouTube channel banner: a soft "
    "sky-blue sky with fluffy white clouds and a faint pastel rainbow arch, "
    "low gentle green hills along the bottom edge, small music notes and "
    "tiny sparkles floating in the air.",
]


# --------------------------------------------------------------------------
# Freistellen und Zusammensetzen
# --------------------------------------------------------------------------

def _remove_plain_background(img: Image.Image, tol: int = 28) -> Image.Image:
    """Einfarbigen (weissen) Hintergrund von den Raendern her entfernen."""
    rgb = img.convert("RGB")
    marker = (1, 254, 3)
    w, h = rgb.size
    for xy in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
               (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]:
        if rgb.getpixel(xy) != marker:
            ImageDraw.floodfill(rgb, xy, marker, thresh=tol)
    mask = Image.new("L", (w, h), 255)
    px, mp = rgb.load(), mask.load()
    for y in range(h):
        for x in range(w):
            if px[x, y] == marker:
                mp[x, y] = 0
    mask = mask.filter(ImageFilter.MinFilter(3)).filter(
        ImageFilter.GaussianBlur(1))
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


def _has_transparency(img: Image.Image) -> bool:
    lo, _ = img.getchannel("A").getextrema()
    return lo < 10


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    scale = max(w / img.width, h / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)),
                     Image.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def compose_banner(bg: Image.Image, figure: Image.Image, settings: dict,
                   out_path: Path) -> Path:
    brand = settings["brand"]
    dark = hex_rgb(brand["colors"]["dark_brown"])
    cream = hex_rgb(brand["colors"]["cream"])
    canvas = _cover(bg.convert("RGB"), BANNER_W, BANNER_H).convert("RGBA")

    # weicher heller Schein hinter Baer und Schrift (bessere Lesbarkeit)
    glow = Image.new("L", (BANNER_W, BANNER_H), 0)
    x0, y0, x1, y1 = SAFE
    ImageDraw.Draw(glow).rounded_rectangle([x0 - 40, y0 - 10, x1 + 40,
                                            y1 + 10], 200, fill=150)
    glow = glow.filter(ImageFilter.GaussianBlur(70))
    canvas.paste(Image.new("RGBA", canvas.size, cream + (255,)), (0, 0), glow)

    # Baer links, Schrift rechts, zusammen mittig im sicheren Bereich
    bbox = figure.getchannel("A").getbbox()
    fig = figure.crop(bbox) if bbox else figure
    fh = (y1 - y0) - 16
    fig = fig.resize((round(fig.width * fh / fig.height), fh), Image.LANCZOS)

    title, tagline = brand["channel_name"], settings["brand_kit"]["tagline"]
    d = ImageDraw.Draw(canvas)
    gap, max_w = 50, (x1 - x0) - 70
    size = 170
    while size > 60:
        tf = font(settings, size)
        sf = font(settings, round(size * 0.36))
        text_w = max(d.textlength(title, font=tf),
                     d.textlength(tagline, font=sf))
        if fig.width + gap + text_w <= max_w:
            break
        size -= 6
    group_w = fig.width + gap + text_w
    gx = round((BANNER_W - group_w) / 2)
    canvas.alpha_composite(fig, (gx, y0 + 8))

    tx = gx + fig.width + gap
    t_box = d.textbbox((0, 0), title, font=tf, stroke_width=10)
    s_box = d.textbbox((0, 0), tagline, font=sf)
    block_h = (t_box[3] - t_box[1]) + 18 + (s_box[3] - s_box[1])
    ty = round((y0 + y1) / 2 - block_h / 2) - t_box[1]
    d.text((tx, ty), title, font=tf, fill=dark, stroke_width=10,
           stroke_fill="white")
    sy = ty + t_box[3] + 18 - s_box[1]
    d.text((tx + 4, sy), tagline, font=sf, fill=hex_rgb(brand["colors"]["brown"]),
           stroke_width=5, stroke_fill="white")

    out = canvas.convert("RGB")
    out.save(out_path, "JPEG", quality=92, optimize=True)
    return out_path


def _circle(img: Image.Image, size: int) -> Image.Image:
    img = _cover(img.convert("RGB"), size, size).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size - 1, size - 1], fill=255)
    img.putalpha(mask)
    return img


def preview_sheet(profiles: list[Path], banners: list[Path], settings: dict,
                  out_path: Path) -> Path:
    """Uebersicht: Profilbilder als Kreis (so zeigt YouTube sie) und die
    Banner so, wie sie am PC und am Handy zu sehen sind."""
    colors = settings["brand"]["colors"]
    dark = hex_rgb(colors["dark_brown"])
    W = 1800
    sheet = Image.new("RGB", (W, 820 + 600 * len(banners)),
                      hex_rgb(colors["cream"]))
    d = ImageDraw.Draw(sheet)
    lf, sf = font(settings, 64), font(settings, 34)
    d.text((60, 40), "Profilbild", font=lf, fill=dark)
    for k, p in enumerate(profiles):
        c = _circle(Image.open(p), 420)
        x = 90 + k * 560
        sheet.paste(c, (x, 150), c)
        d.text((x + 190, 590), str(k + 1), font=lf, fill=dark)
    y = 720
    d.text((60, y), "Banner (oben: PC, unten: Handy)", font=lf, fill=dark)
    y += 100
    for k, p in enumerate(banners):
        b = Image.open(p)
        x0, y0, x1, y1 = SAFE
        desktop = b.crop((0, y0, BANNER_W, y1)).resize((1560, 258))
        mobile = b.crop(SAFE).resize((942, 258))
        d.text((60, y + 100), "AB"[k], font=lf, fill=dark)
        sheet.paste(desktop, (180, y))
        sheet.paste(mobile, (180, y + 278))
        d.text((1140, y + 380), "Handy-Ausschnitt", font=sf, fill=dark)
        y += 600
    sheet.save(out_path, "JPEG", quality=90)
    return out_path


# --------------------------------------------------------------------------

def make_candidates(settings: dict) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    refs = reference_images(settings)
    who, style = _who(settings, bool(refs)), _style(settings)
    circle_note = ("Channel profile picture: centered, the head fills about "
                   "two thirds of the image and everything important stays "
                   "inside the central circle, because YouTube crops it to a "
                   "circle.")

    profiles = []
    for k, idea in enumerate(PROFILE_IDEAS, 1):
        p = OUT_DIR / f"profil_{k}.png"
        print(f"  Profilbild {k}...")
        img = _request(f"{circle_note} {idea} {who} {style}", settings,
                       "1024x1024", refs)
        img.convert("RGB").save(p)
        profiles.append(p)

    print("  Baer fuer den Banner...")
    fig_prompt = ("Full-body picture of the bear standing and waving happily "
                  "with one paw, cheerful pose, whole body visible from ears "
                  f"to feet. {who} {style}")
    try:
        fig = _request(fig_prompt + " Isolated character on a transparent "
                       "background, no ground, no shadow.", settings,
                       "1024x1536", refs, background="transparent")
    except RuntimeError as e:
        print(f"  Transparenz nicht moeglich ({e}), stelle selbst frei...")
        fig = None
    if fig is None or not _has_transparency(fig):
        fig = _request(fig_prompt + " Isolated on a plain pure white "
                       "background, no ground, no shadow.", settings,
                       "1024x1536", refs)
        fig = _remove_plain_background(fig)
    fig_path = OUT_DIR / "figur.png"
    fig.save(fig_path)

    banners = []
    for k, scene in enumerate(BANNER_SCENES):
        letter = "AB"[k]
        print(f"  Banner {letter}...")
        bg = _request(f"{scene} The middle band of the picture is calm, "
                      "light and simple (a character and the channel name "
                      "will be placed there). No characters, no animals, "
                      f"no people. {style}", settings, "1536x1024", [])
        bg.convert("RGB").save(OUT_DIR / f"hintergrund_{letter}.png")
        banners.append(compose_banner(bg, fig, settings,
                                      OUT_DIR / f"banner_{letter}.jpg"))

    sheet = preview_sheet(profiles, banners, settings,
                          OUT_DIR / "vorschau.jpg")
    return {"profiles": profiles, "banners": banners, "figure": fig_path,
            "preview": sheet}
