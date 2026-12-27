"""
thumbnail_generator.py
----------------------
YouTube-Thumbnail (1280x720 JPG) und Vorschaubild des Shorts (1080x1920).

Lieder (song_thumbnail):
  1. Eigenes Thumbnail-Bild ueber Gemini (gleiches Modell, Stil und
     Figuren-Vorlagen wie die Szenenbilder, Humbi-Vorlage zuerst):
     Nahaufnahme, Humbi (und hoechstens ein Freund aus dem Lied) gross mit
     froehlichem Gesicht, eindeutiges Motiv des Liedes, Figuren rechts/Mitte,
     links oben ruhige Flaeche fuer den Titel, keine Schrift im Bild.
     Kosten: ein Gemini-Bild pro Video. Liegt assets/prepared/<song-id>/
     thumbnail.png (oder .jpg), wird dieses genommen.
  2. Klappt das nicht: das Szenenbild, in dem Humbis Gesicht am groessten
     ist.
Geschichten (story_pipeline) rufen generate_thumbnail mit ihrem eigenen
Thumbnail-Bild auf und bekommen dasselbe Overlay.

Overlay (render_thumbnail): kein Balken mehr. Kurzer Titel (max. 4 Woerter,
sonst automatisch gekuerzt), grosse Poppins-Schrift mit Kontur in der
freien Ecke. Ein guenstiges Gemini-Textmodell meldet, wo die Figuren sind
(gemini_image.detect_characters); Titel und Logo-Badge kommen nie auf ein
Gesicht und moeglichst nicht auf Figuren. Ohne Erkennung entscheidet die
ruhigste Bildecke.

YouTube-Qualitaetsprinzipien fuer Kinderinhalte: freundliche, natuerliche
Gesichter, nichts Reisserisches, keine Schockeffekte, kein Stichwort-Text.
"""

import io
import re
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageStat

from .brand_assets import avatar, font, hex_rgb

SIZE = (1280, 720)
SHORT_SIZE = (1080, 1920)
MAX_WORDS = 4

Box = tuple[float, float, float, float]          # x0, y0, x1, y1 (Pixel)


# --------------------------------------------------------------------------
# Titel kuerzen
# --------------------------------------------------------------------------

_LEAD = re.compile(r"^(little bear(['’]s)?|humbi(['’]s)?|the bear['’]s|"
                   r"let['’]s)\s+", re.I)
_ARTICLE = re.compile(r"^(a|an|the)\s+", re.I)
_STOP = {"the", "a", "an", "and", "to", "with", "in", "on", "at", "for",
         "of", "my", "your", "our", "his", "her", "is", "are", "it", "we",
         "i", "you", "all", "so", "up"}
_CUT = {"in", "on", "at", "with", "for", "to", "into", "from", "under",
        "before", "after", "and"}
MAX_CHARS = 24      # kurze Saetze ("Look How Big We Grow") bleiben ganz


def short_title(title: str, max_words: int = MAX_WORDS) -> str:
    """Kurzer Thumbnail-Titel: hoechstens max_words Woerter (oder kurz
    genug), sonst der Kernbegriff. 'Wash Every Finger Clean' bleibt,
    'Snowy Boots on the Mat' -> 'Snowy Boots', 'Little Bear's Bath Time
    Bop' -> 'Bath Time Bop', 'Open the Box, Say Thank You' -> 'Open the
    Box'."""
    t = re.split(r"\s[|\-–—]\s|[|]", title)[0]
    t = re.sub(r"\(.*?\)|\[.*?\]", "", t)
    t = re.sub(r"[^\w\s'’!?,.&-]", "", t)            # Emojis u. a.
    t = re.sub(r"\s+", " ", t).strip(" ,.-")

    def ok(x: str) -> bool:
        return len(x.split()) <= max_words or len(x) <= MAX_CHARS

    if ok(t):
        return t
    for rx in (_LEAD, _ARTICLE):
        t2 = rx.sub("", t).strip()
        if len(t2.split()) >= 2:
            t = t2
    if ok(t):
        return t
    # 1. erster Satzteil (vor Komma, ! oder ?)
    first = re.split(r"[,!?]", t)[0].strip()
    if 2 <= len(first.split()) <= max_words:
        return first
    # 2. vor der ersten Praeposition abschneiden (mind. zwei Woerter davor)
    plain = re.sub(r"[,!?.]", "", t).split()
    for i, w in enumerate(plain):
        if i >= 2 and w.lower() in _CUT:
            if i <= max_words:
                return " ".join(plain[:i])
            break
    # 3. die ersten Woerter, ohne Fuellwort am Ende
    cut = plain[:max_words]
    while len(cut) > 2 and cut[-1].lower() in _STOP:
        cut.pop()
    return " ".join(cut)


_WEAK = _STOP | {"every", "each", "some", "this", "that", "little",
                 "bear", "bear's", "humbi", "humbi's", "time", "song"}


def thumb_text(song: dict, settings: dict | None = None) -> str:
    """Thumbnail-Text (Owner-Regel 28.12.2026): hoechstens
    thumbnails.max_words Woerter (Standard 2). Feld thumbnail_text im Lied
    gewinnt, sonst die zwei wichtigsten Woerter des Titels."""
    n = int(((settings or {}).get("thumbnails") or {}).get("max_words", 2))
    own = str(song.get("thumbnail_text") or "").strip()
    if own:
        # "&" und aehnliche Zeichen zaehlen nicht als Wort ("Jack & Jill")
        out, k = [], 0
        for tok in own.split():
            if re.search(r"\w", tok):
                if k == n:
                    break
                k += 1
            out.append(tok)
        return " ".join(out).rstrip(" &+-")
    t = short_title(song.get("title", ""), max_words=n)
    words = re.sub(r"[,!?.]", "", t).split()
    if len(words) <= n:
        return " ".join(words)
    strong = [w for w in words if w.lower() not in _WEAK]
    pick = strong[:n] if len(strong) >= n else words[:n]
    return " ".join(pick)


# --------------------------------------------------------------------------
# Geometrie
# --------------------------------------------------------------------------

def _cover_box(img: Image.Image, w: int, h: int) -> tuple[float, int, int]:
    scale = max(w / img.width, h / img.height)
    left = (round(img.width * scale) - w) // 2
    top = (round(img.height * scale) - h) // 2
    return scale, left, top


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    scale, left, top = _cover_box(img, w, h)
    img = img.resize((round(img.width * scale), round(img.height * scale)),
                     Image.LANCZOS)
    return img.crop((left, top, left + w, top + h))


def _map_box(b, src: Image.Image, w: int, h: int) -> Box:
    """Box (0..1 im Originalbild) -> Pixel im 'cover'-zugeschnittenen Bild."""
    scale, left, top = _cover_box(src, w, h)
    return (b[0] * src.width * scale - left, b[1] * src.height * scale - top,
            b[2] * src.width * scale - left, b[3] * src.height * scale - top)


def _pad(b: Box, px: float) -> Box:
    return (b[0] - px, b[1] - px, b[2] + px, b[3] + px)


def _overlap(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _busy(edges: Image.Image, b: Box) -> float:
    """Wie unruhig ist die Flaeche (0..1)? Kanten-Mittelwert."""
    x0, y0 = max(0, int(b[0])), max(0, int(b[1]))
    x1, y1 = min(edges.width, int(b[2])), min(edges.height, int(b[3]))
    if x1 <= x0 or y1 <= y0:
        return 1.0
    return ImageStat.Stat(edges.crop((x0, y0, x1, y1))).mean[0] / 255


def _wrap(draw, text: str, fnt, max_w: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for wd in words:
        trial = (cur + " " + wd).strip()
        if draw.textlength(trial, font=fnt) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    return lines


def _balanced(draw, text: str, fnt, n: int) -> list[str] | None:
    """Text auf genau n Zeilen, so dass die breiteste Zeile moeglichst
    schmal ist (gleichmaessiger Block statt 'Papa / Checks My / Teeth')."""
    from itertools import combinations
    words = text.split()
    if n > len(words):
        return None
    best = None
    for cuts in combinations(range(1, len(words)), n - 1):
        idx = (0,) + cuts + (len(words),)
        lines = [" ".join(words[idx[i]:idx[i + 1]]) for i in range(n)]
        wmax = max(draw.textlength(ln, font=fnt) for ln in lines)
        if best is None or wmax < best[0]:
            best = (wmax, lines)
    return best[1]


# --------------------------------------------------------------------------
# Overlay
# --------------------------------------------------------------------------

def _figures(chars: list[dict], src: Image.Image, w: int, h: int
             ) -> tuple[list[Box], list[Box]]:
    faces = [_map_box(c["face"], src, w, h) for c in chars]
    bodies = [_map_box(c["body"], src, w, h) for c in chars]
    return faces, bodies


def _layout_title(img: Image.Image, title: str, settings: dict,
                  faces: list[Box], bodies: list[Box], edges: Image.Image
                  ) -> tuple:
    """Titel so gross wie moeglich an die ruhigste Stelle, die kein Gesicht
    beruehrt und moeglichst wenig von den Figuren verdeckt (oben bevorzugt,
    links oben am liebsten). Rueckgabe (font, lines, x, y, box, size,
    stroke)."""
    w, h = img.size
    m = int(h * 0.045)
    draw = ImageDraw.Draw(img)
    face_pad = [_pad(f, h * 0.03) for f in faces]
    best = None
    max_size, min_size = int(h * 0.19), int(h * 0.105)
    for size in range(max_size, min_size - 1, -6):
        fnt = font(settings, size)
        stroke = max(4, size // 11)
        line_h = int(size * 1.08)
        for n in (1, 2, 3):
            lines = _balanced(draw, title, fnt, n)
            if not lines:
                continue
            bw = max(draw.textlength(ln, font=fnt) for ln in lines)                 + 2 * stroke
            bh = line_h * len(lines) + int(size * 0.18) + 2 * stroke
            if bw > w - 2 * m:
                continue
            for row, y in (("top", m), ("bottom", h - m - bh)):
                for k in range(13):
                    x = m + (w - 2 * m - bw) * k / 12
                    box = (x, y, x + bw, y + bh)
                    face_hit = sum(_overlap(box, f) for f in face_pad)
                    body = sum(_overlap(box, b) for b in bodies) / _area(box)
                    score = (body * 6 + _busy(edges, box) * 4
                             + (0.8 if row == "bottom" else 0)
                             + (k / 12) * 0.35 + len(lines) * 0.12
                             - (size - min_size) / (max_size - min_size) * 1.6)
                    cand = (face_hit > 0, face_hit, score, fnt, lines, x, y,
                            box, size, stroke)
                    if best is None or cand[:3] < best[:3]:
                        best = cand
    _, _, _, fnt, lines, x, y, box, size, stroke = best
    return fnt, lines, x, y, box, size, stroke


def _draw_title(img: Image.Image, settings: dict, fnt, lines, x, y, size,
                stroke, align: str = "left") -> None:
    colors = settings["brand"]["colors"]
    dark = hex_rgb(colors["dark_brown"])
    draw = ImageDraw.Draw(img)
    line_h = int(size * 1.08)
    bw = max(draw.textlength(ln, font=fnt) for ln in lines)
    # weicher Schatten fuer Lesbarkeit auf jedem Hintergrund (kein Balken)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    pos = []
    for i, ln in enumerate(lines):
        tw = draw.textlength(ln, font=fnt)
        lx = x + stroke + (bw - tw) / 2 if align == "center" else x + stroke
        ly = y + stroke + i * line_h
        pos.append((lx, ly, ln))
        sd.text((lx + size * 0.04, ly + size * 0.06), ln, font=fnt,
                fill=dark + (150,), stroke_width=stroke + 2,
                stroke_fill=dark + (150,))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(size / 14)))
    draw = ImageDraw.Draw(img)
    fills = [(255, 255, 255), hex_rgb(colors["yellow"])]
    for i, (lx, ly, ln) in enumerate(pos):
        draw.text((lx, ly), ln, font=fnt, fill=fills[i % 2] + (255,),
                  stroke_width=stroke, stroke_fill=dark + (255,))


def _place_badge(w: int, h: int, size: int, faces, bodies, avoid
                 ) -> tuple[int, int] | None:
    """Logo-Badge: unten rechts, wenn dort kein Gesicht/Titel ist und kaum
    Figur; sonst eine andere freie Ecke; sonst None (weglassen)."""
    m = int(h * 0.035)
    spots = [(w - size - m, h - size - m, 0.0), (m, h - size - m, 0.25),
             (w - size - m, m, 0.35), (m, m, 0.45)]
    best = None
    for x, y, pref in spots:
        box = (x, y, x + size, y + size)
        if any(_overlap(box, _pad(f, h * 0.015)) for f in faces):
            continue
        if any(_overlap(box, _pad(a, h * 0.015)) for a in avoid):
            continue
        body = sum(_overlap(box, b) for b in bodies) / _area(box)
        if body > 0.35:
            continue
        if best is None or body + pref < best[0]:
            best = (body + pref, (int(x), int(y)))
    return best[1] if best else None


def render_thumbnail(base_image: Path, title: str, settings: dict,
                     out_path: Path, chars: list[dict] | None = None,
                     detect: bool = True) -> Path:
    """Thumbnail 1280x720: Bild, kurzer Titel in der freien Ecke, Logo-Badge
    (unten rechts, sonst eine freie Ecke, notfalls weglassen)."""
    from . import gemini_image
    w, h = SIZE
    src = Image.open(base_image).convert("RGB")
    if chars is None:
        chars = gemini_image.detect_characters(
            base_image, settings["images"].get("vision_model")) \
            if detect else []
    img = _cover(src, w, h).convert("RGBA")
    faces, bodies = _figures(chars, src, w, h)
    edges = img.convert("L").filter(ImageFilter.FIND_EDGES) \
        .filter(ImageFilter.BoxBlur(6))

    text = short_title(title)
    fnt, lines, x, y, box, size, stroke = _layout_title(
        img, text, settings, faces, bodies, edges)
    _draw_title(img, settings, fnt, lines, x, y, size, stroke,
                "left" if x < w * 0.2 else "center")

    for badge in (int(h * 0.24), int(h * 0.18)):
        bpos = _place_badge(w, h, badge, faces, bodies, [box])
        if bpos:
            img.alpha_composite(avatar(settings, badge,
                                       ring=max(6, badge // 22)), bpos)
            break

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, "JPEG", quality=90, optimize=True)
    return out_path


def generate_thumbnail(base_image: Path, title: str, settings: dict,
                       out_path: Path) -> Path:
    """Fuer Geschichten und aeltere Aufrufe: neues Overlay auf base_image.
    base_image ist immer ein rohes Bild (Thumbnail-Bild oder Szenenbild aus
    story_art), nie ein Standbild aus dem fertigen Video: dort waeren
    Untertitel eingebrannt."""
    return render_thumbnail(base_image, title, settings, out_path)


# --------------------------------------------------------------------------
# Lieder: eigenes Thumbnail-Bild ueber Gemini
# --------------------------------------------------------------------------

def _scenes(song: dict) -> list[tuple[str, str]]:
    out = []
    for s in song.get("sections", []):
        for sc in s.get("scenes") or ([s["scene"]] if s.get("scene") else []):
            out.append((s.get("name", ""), sc))
    return out


def thumbnail_friend(song: dict, settings: dict | None = None) -> str | None:
    """Hoechstens ein Freund: die Figur, die im Lied am haeufigsten
    vorkommt. Seit 28.12.2026 Standard: kein Freund, nur Humbi gross
    (settings.json -> thumbnails.friend true = wieder mit Freund)."""
    from .image_generator import gemini_characters
    if not ((settings or {}).get("thumbnails") or {}).get("friend", False):
        return None
    if song.get("thumbnail_characters") is not None:
        figs = [f for f in song["thumbnail_characters"] if f != "humbi"]
        return figs[0] if figs else None
    count = Counter(f for _, sc in _scenes(song)
                    for f in gemini_characters(sc))
    return count.most_common(1)[0][0] if count else None


def thumbnail_motif(song: dict) -> str:
    """Motiv des Liedes: eigener Eintrag 'thumbnail_image' oder die Szene
    des ersten Refrains."""
    if song.get("thumbnail_image"):
        return song["thumbnail_image"].strip()
    scenes = _scenes(song)
    chorus = next((sc for name, sc in scenes if "chorus" in name.lower()),
                  scenes[0][1] if scenes else "")
    return chorus.strip()


def thumbnail_object(song: dict) -> str:
    """Der eine Gegenstand im Thumbnail (Feld thumbnail_object im Lied),
    sonst eine Bitte an Gemini, selbst den passendsten zu waehlen."""
    if song.get("thumbnail_object"):
        return str(song["thumbnail_object"]).strip()
    goal = song.get("learning_goal", "")
    return ("one single simple object that best stands for the song "
            f"\"{song['title']}\"" + (f" (about: {goal})" if goal else "")
            + ", for example a toy, a fruit, a vehicle or an animal toy")


def build_thumbnail_prompt(song: dict, friend: str | None) -> str:
    """Owner-Regel 28.12.2026: ein grosses, froehliches Humbi-Gesicht, ein
    Gegenstand, ruhiger Hintergrund mit Platz fuer hoechstens zwei Woerter."""
    from .image_generator import GEMINI_MASCOT, GEMINI_STYLE
    who = ("the little bear cub with headphones from the first attached "
           "reference image")
    friend_txt = ""
    if friend:
        nice = friend.replace("_", " ").title()
        friend_txt = (f" Next to him, smaller and slightly behind, {nice} from "
                      "the second attached reference image, also smiling and "
                      "looking exactly like the reference.")
    return (
        "Create an image. A YouTube thumbnail illustration for a toddler "
        f"song called \"{song['title']}\". "
        f"Big close-up of {who}: his head and shoulders fill about two "
        "thirds of the picture height, he faces the viewer with a big, warm, "
        "happy smile and bright sparkling eyes."
        f"{friend_txt} He holds or points at exactly ONE object, shown large "
        f"and very clear: {thumbnail_object(song)}. No other objects and no "
        "other characters. "
        "Composition: the bear and the object stand in the right 60 percent "
        "of the picture; his whole face is large and fully visible and "
        "nothing covers it. The left 40 percent, especially the upper-left "
        "area, is a calm, plain, softly out-of-focus background in one "
        "bright colour (sky, wall or meadow) with nothing in it. The "
        "bottom-right corner is also calm and plain. Show exactly one bear "
        "cub (the one with headphones), no copies of him. His head is "
        "completely inside the picture with some space around it. "
        "Friendly and natural expression: no shocked or screaming face, no "
        "wide-open mouth, nothing scary. Keep the bear cub's face, fur "
        f"colour, proportions and headphones exactly the same ({GEMINI_MASCOT}). "
        f"Style: {GEMINI_STYLE}, bright colours and strong contrast so it "
        "reads well as a small picture. Wide 16:9 landscape composition, the "
        "illustration fills the whole frame edge to edge: no border, no "
        "frame. Child-friendly and safe for toddlers. Absolutely no text "
        "anywhere in the picture: no title, no words, no letters, no "
        "numbers, no logos, no watermark.")


def generate_thumbnail_image(song: dict, settings: dict, out_path: Path
                             ) -> Path:
    """Ein Gemini-Bild fuer das Thumbnail (vorhandenes wird wiederverwendet)."""
    from . import gemini_image
    from .image_generator import _gemini_dir, prepared_image
    ready = prepared_image(song["id"], "thumbnail", settings)
    if ready is not None:
        return ready
    if out_path.exists():
        return out_path
    d = _gemini_dir(settings)
    refs = [d / "humbi_full.png"]
    if not refs[0].exists():
        raise RuntimeError(f"Gemini-Vorlage fehlt: {refs[0]}")
    friend = thumbnail_friend(song, settings)
    if friend and (d / f"{friend}_full.png").exists():
        refs.append(d / f"{friend}_full.png")
    else:
        friend = None
    raw = gemini_image.generate(build_thumbnail_prompt(song, friend), refs,
                                settings["images"].get("model"), "16:9")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.open(io.BytesIO(raw)).convert("RGB").save(out_path, "PNG")
    return out_path


def best_scene(images: dict[int, list[Path]], settings: dict,
               detect: bool = True, limit: int = 8
               ) -> tuple[Path, list[dict]]:
    """Szenenbild, in dem Humbis Gesicht am groessten ist."""
    from . import gemini_image
    paths = list(dict.fromkeys(p for k in sorted(images) for p in images[k]))
    if not paths:
        raise RuntimeError("keine Szenenbilder fuer das Thumbnail")
    if not detect:
        return paths[0], []
    best = (-1.0, paths[0], [])
    for p in paths[:limit]:
        chars = gemini_image.detect_characters(
            p, settings["images"].get("vision_model"))
        humbi = [c for c in chars if c["humbi"]] or []
        size = max((_area(c["face"]) for c in humbi), default=0.0)
        if size > best[0]:
            best = (size, p, chars)
    return best[1], best[2]


def song_thumbnail(song: dict, images: dict[int, list[Path]], settings: dict,
                   work: Path, demo: bool = False) -> dict:
    """Thumbnail eines Liedes. Rueckgabe {"thumbnail", "base", "chars"}."""
    from . import gemini_image
    out = work / f"{song['id']}.jpg"
    base, chars = None, None
    use_gemini = not demo and str(settings["images"].get(
        "provider", "")).lower() == "gemini"
    if use_gemini:
        try:
            base = generate_thumbnail_image(song, settings,
                                            work / "thumb_base.png")
        except Exception as e:  # noqa: BLE001
            print(f"  Thumbnail-Bild fehlgeschlagen ({str(e)[:200]}), "
                  "nehme das beste Szenenbild.")
    if base is None:
        base, chars = best_scene(images, settings, detect=not demo)
    elif not demo:
        chars = gemini_image.detect_characters(
            base, settings["images"].get("vision_model"))
    render_thumbnail(base, thumb_text(song, settings), settings, out,
                     chars=chars or [], detect=False)
    return {"thumbnail": out, "base": base, "chars": chars or []}


# --------------------------------------------------------------------------
# Shorts: Vorschaubild 9:16 aus dem Thumbnail-Bild
# --------------------------------------------------------------------------

def short_cover(base_image: Path, title: str, settings: dict, out_path: Path,
                chars: list[dict] | None = None) -> Path:
    """1080x1920: oben der Titel auf weichem Hintergrund, darunter ein
    3:4-Ausschnitt um die Figuren (Gesichter nie unter dem Titel). Das
    Kanal-Logo zeigt YouTube/TikTok ohnehin daneben, daher kein Badge."""
    W, H = SHORT_SIZE
    src = Image.open(base_image).convert("RGB")
    chars = chars or []
    bg = _cover(src, W, H).filter(ImageFilter.GaussianBlur(28))
    bg = Image.blend(bg, Image.new("RGB", (W, H), hex_rgb(
        settings["brand"]["colors"]["cream"])), 0.35).convert("RGBA")

    # Ausschnitt 3:4 (volle Hoehe) um die Gesichter
    ch = src.height
    cw = min(src.width, round(ch * 3 / 4))
    if chars:
        humbi = [c for c in chars if c["humbi"]] or chars
        xs = [(c["face"][0] + c["face"][2]) / 2 for c in humbi[:2]]
        cx = sum(xs) / len(xs) * src.width
    else:
        cx = src.width / 2
    x0 = int(min(max(0, cx - cw / 2), src.width - cw))
    panel = src.crop((x0, 0, x0 + cw, ch)).resize((W, round(W * 4 / 3)),
                                                  Image.LANCZOS)
    py = H - panel.height
    fade = int(H * 0.04)                       # weicher Uebergang oben
    mask = Image.new("L", panel.size, 255)
    md = ImageDraw.Draw(mask)
    for i in range(fade):
        md.line([(0, i), (panel.width, i)], fill=int(255 * i / fade))
    bg.paste(panel, (0, py), mask)

    text = short_title(title)
    draw = ImageDraw.Draw(bg)
    room = py - int(H * 0.06)
    for size in range(150, 70, -6):
        fnt = font(settings, size)
        stroke = max(4, size // 11)
        lines = _wrap(draw, text, fnt, int(W * 0.88))
        line_h = int(size * 1.08)
        th = line_h * len(lines) + 2 * stroke
        if len(lines) <= 3 and th <= room:
            break
    bw = max(draw.textlength(ln, font=fnt) for ln in lines) + 2 * stroke
    _draw_title(bg, settings, fnt, lines, (W - bw) / 2,
                int(H * 0.03) + (room - th) / 2, size, stroke, "center")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(out_path, "JPEG", quality=88, optimize=True)
    return out_path
