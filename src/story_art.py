"""
story_art.py
------------
Bilder fuer die Geschichten (gleiches Modell wie die Lieder, settings ->
stories -> images -> provider/model; Standard Gemini):

  0. Gemini: Figuren-Vorlagen sind dieselben wie bei den Liedern
     (assets/brand/gemini/<figur>_full.png, Little Bear = humbi_full.png),
     Stil-Prompt wie bei den Liedern (image_generator.GEMINI_*). Die Humbi-
     Vorlage geht immer als erstes Bild mit (auch als Stilvorlage, wenn
     Humbi nicht in der Szene ist), danach jede Figur der Szene. Fehlt fuer
     eine Figur die Gemini-Vorlage, wird sie EINMAL aus der alten Vorlage im
     Gemini-Stil erzeugt und unter stories/characters/gemini/ gespeichert;
     Varianten (z. B. Finn ohne Schal) ebenso.

  1. Figuren-Vorlagen: Fehlt das Vorlagebild einer Figur (z. B. Mama Bear),
     wird es EINMAL im Stil von Little Bear erzeugt und unter
     stories/characters/ gespeichert. Danach sieht die Figur in jeder Folge
     gleich aus.
  2. Szenenbilder: ein Bild pro Szene. Die Vorlagebilder der Figuren, die in
     der Szene vorkommen, werden mitgeschickt.
  3. Thumbnail-Bild: eigenes Bild mit den Hauptfiguren gross im Bild.
  4. Looks (Varianten): Eine Folge kann fuer eine Figur eine Variante aus
     settings -> stories -> characters -> <figur> -> variants waehlen, z. B.
     Finn ohne Schal: "looks": {"finn": "no_scarf"} in der Folge (gilt fuer
     alle Szenen und das Thumbnail) oder in einer einzelnen Szene ("default"
     = normales Aussehen). Das Vorlagebild der Variante entsteht beim ersten
     Gebrauch EINMAL aus dem normalen Vorlagebild und wird gespeichert.

Mehrere Bilder werden gleichzeitig angefragt (settings -> stories ->
images -> workers). Lehnt das Bildmodell eine Szene ab, wird eine
einfachere Beschreibung versucht, sonst das vorige Bild weiterverwendet.
"""

import base64
import io
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from PIL import Image, ImageDraw

from .brand_assets import card_background, font, hex_rgb
from .brand_kit import _has_transparency, _remove_plain_background
from .config import resolve
from .image_generator import (GEMINI_EDGE, GEMINI_FRAME, GEMINI_MASCOT,
                              GEMINI_SAFE, GEMINI_STYLE, _prepare_reference)

API_BASE = "https://api.openai.com/v1/images"


class ImageRejected(RuntimeError):
    """Das Bildmodell lehnt die Beschreibung ab (z. B. Sicherheitsfilter)."""


class ImageFatal(RuntimeError):
    """Zugang/Guthaben fehlt: sofort abbrechen statt weiter zu versuchen."""


# --------------------------------------------------------------------------
# Anfrage
# --------------------------------------------------------------------------

def _request_gemini(prompt: str, refs: list[Path], size: str, model: str,
                    background: str | None) -> Image.Image:
    from . import gemini_image as gi
    if background == "transparent":
        # Gemini kann keinen durchsichtigen Hintergrund: gleich den Weg mit
        # weissem Hintergrund nehmen (wird danach freigestellt).
        raise ImageRejected("Gemini: kein transparenter Hintergrund")
    try:
        return gi.generate_image(prompt, refs, model,
                                 gi.aspect_for_size(size)).convert("RGBA")
    except gi.GeminiFatal as e:
        raise ImageFatal(str(e)) from e
    except gi.GeminiRejected as e:
        raise ImageRejected(str(e)) from e


def _request(prompt: str, settings: dict, refs: list[Path], size: str,
             quality: str, model: str, background: str | None = None
             ) -> Image.Image:
    if _use_gemini(settings):
        return _request_gemini(prompt, refs, size, model, background)
    key = os.environ.get("IMAGE_API_KEY", "")
    if not key:
        raise RuntimeError("IMAGE_API_KEY ist nicht gesetzt.")
    headers = {"Authorization": f"Bearer {key}"}
    data = {"model": model, "prompt": prompt, "size": size,
            "quality": quality, "n": "1"}
    if background:
        data["background"] = background
        data["output_format"] = "png"
    last = ""
    for attempt in range(5):
        try:
            if refs:
                files = [("image[]", (f"ref_{i}.png",
                                      _prepare_reference(p, settings),
                                      "image/png"))
                         for i, p in enumerate(refs)]
                resp = requests.post(f"{API_BASE}/edits", headers=headers,
                                     files=files, data=data, timeout=300)
            else:
                resp = requests.post(f"{API_BASE}/generations",
                                     headers=headers, json={**data, "n": 1},
                                     timeout=300)
        except requests.RequestException as e:
            last = str(e)
            time.sleep(10 * (attempt + 1))
            continue
        if resp.status_code == 200:
            raw = base64.b64decode(resp.json()["data"][0]["b64_json"])
            return Image.open(io.BytesIO(raw)).convert("RGBA")
        last = f"{resp.status_code}: {resp.text[:300]}"
        low = resp.text.lower()
        if resp.status_code in (401, 403) or "insufficient_quota" in low \
                or "billing" in low:
            raise ImageFatal(f"OpenAI: kein Zugriff oder kein Guthaben "
                             f"({last}).")
        if resp.status_code == 400:
            raise ImageRejected(last)
        # 429 (Limit) oder Serverfehler -> warten und nochmal
        time.sleep(15 * (attempt + 1))
    raise RuntimeError(f"Bild fehlgeschlagen ({last}).")


def _use_gemini(settings: dict) -> bool:
    return str(settings["stories"].get("images", {}).get(
        "provider", settings["images"].get("provider", "openai"))
    ).lower() == "gemini"


def _cfg(settings: dict) -> dict:
    c = settings["stories"].get("images", {})
    return {"model": c.get("model", settings["images"]["model"]),
            "quality": c.get("quality", "medium"),
            "size": c.get("size", "1536x1024"),
            "workers": int(c.get("workers", 3))}


def _style(settings: dict) -> str:
    return (f"Style: {settings['brand']['style']}. Child-friendly, warm and "
            "safe for toddlers, nothing scary. No text, no letters, no "
            "numbers, no logos, no watermark, no border.")


# --------------------------------------------------------------------------
# Figuren-Vorlagen
# --------------------------------------------------------------------------

# Gemini-Vorlagen: Datei <name>_full.png; Little Bear heisst dort humbi
GEMINI_FILE = {"little_bear": "humbi"}
GEMINI_OWN_DIR = "stories/characters/gemini"


def _gemini_dir(settings: dict) -> Path:
    return resolve(settings["stories"].get("images", {}).get(
        "gemini_refs_dir", settings["images"].get("gemini_refs_dir",
                                                  "assets/brand/gemini")))


def gemini_ref(settings: dict, key: str) -> Path:
    """Gemini-Vorlage einer Figur: zuerst die gemeinsame Vorlage der Lieder,
    sonst die einmalig fuer die Geschichten erzeugte."""
    shared = _gemini_dir(settings) / f"{GEMINI_FILE.get(key, key)}_full.png"
    if shared.exists():
        return shared
    return resolve(f"{GEMINI_OWN_DIR}/{key}_full.png")


def _style_ref(settings: dict) -> Path:
    if _use_gemini(settings):
        humbi = gemini_ref(settings, "little_bear")
        if not humbi.exists():
            raise RuntimeError(f"Gemini-Vorlage fehlt: {humbi}")
        return humbi
    return resolve(settings["stories"]["characters"]["little_bear"]
                   ["reference"])


def _new_gemini_figure(settings: dict, key: str, c: dict) -> Image.Image:
    """Einmalig: Figur im Gemini-Stil aus der alten Vorlage neu zeichnen."""
    cfg = settings["brand_kit"]
    old = resolve(c["reference"])
    refs = [_style_ref(settings)] + ([old] if old.exists() else [])
    redraw = (" The second reference image shows the old design of "
              f"{c['name']}: keep the same character, colours and clothes, "
              "but redraw it in the style of the first image."
              if old.exists() else "")
    prompt = (
        "Create an image. Character design for a children's story series: "
        f"full-body picture of {c['name']}, {c['description']}. Standing in "
        "a friendly, relaxed pose, facing the viewer, the whole body visible "
        f"from head to feet.{redraw} The first reference image (a bear cub "
        "with headphones) shows the drawing style of the series. Style: "
        f"{GEMINI_STYLE}. Draw only {c['name']}, do not draw the bear cub. "
        f"{GEMINI_SAFE} Isolated on a plain pure white background, no "
        "ground, no shadow.")
    img = _request(prompt, settings, refs, "1024x1536", cfg["quality"],
                   cfg["model"])
    return _remove_plain_background(img)


def character_refs(settings: dict, demo: bool = False,
                   needed: set[str] | None = None) -> tuple[dict, list[str]]:
    """Gibt ({figur: vorlagebild}, [neu erzeugte figuren]) zurueck."""
    chars = settings["stories"]["characters"]
    refs, new = {}, []
    gemini = _use_gemini(settings) and not demo
    style_ref = _style_ref(settings)
    for key, c in chars.items():
        path = gemini_ref(settings, key) if gemini else resolve(c["reference"])
        if path.exists():
            refs[key] = path
            continue
        if needed is not None and key not in needed:
            continue
        if not c.get("description"):
            continue
        if demo:
            path = resolve(f"assets/output/demo_characters/{key}.png")
            path.parent.mkdir(parents=True, exist_ok=True)
            _demo_figure(c["name"], path)
            refs[key] = path
            continue
        print(f"  Erzeuge Vorlagebild fuer {c['name']} (einmalig)...")
        if gemini:
            img = _new_gemini_figure(settings, key, c)
            bbox = img.getchannel("A").getbbox()
            if bbox:
                img = img.crop(bbox)
            path.parent.mkdir(parents=True, exist_ok=True)
            img.save(path)
            refs[key] = path
            new.append(key)
            continue
        cfg = settings["brand_kit"]
        prompt = (
            f"Character design for a children's story series: full-body "
            f"picture of {c['name']}, {c['description']}. Standing in a "
            "friendly, relaxed pose, facing the viewer, the whole body "
            "visible from head to feet. The reference image shows the "
            "drawing style of the series (the bear cub Little Bear): use "
            "exactly the same flat style, outlines, shading, colours and "
            f"cute rounded proportions. Draw only {c['name']}, do not draw "
            f"the bear cub. {_style(settings)}")
        try:
            img = _request(prompt + " Isolated character on a transparent "
                           "background, no ground, no shadow.", settings,
                           [style_ref], "1024x1536", cfg["quality"],
                           cfg["model"], background="transparent")
        except ImageRejected:
            img = None
        if img is None or not _has_transparency(img):
            img = _request(prompt + " Isolated on a plain pure white "
                           "background, no ground, no shadow.", settings,
                           [style_ref], "1024x1536", cfg["quality"],
                           cfg["model"])
            img = _remove_plain_background(img)
        bbox = img.getchannel("A").getbbox()
        if bbox:
            img = img.crop(bbox)
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path)
        refs[key] = path
        new.append(key)
    return refs, new


def display_name(settings: dict, tag: str) -> str:
    """Name fuer Anzeigen; "finn:no_scarf" -> "Finn (ohne Schal)"."""
    key, _, look = tag.partition(":")
    name = settings["stories"]["characters"][key]["name"]
    if not look:
        return name
    v = _variant(settings, key, look) or {}
    return f"{name} ({v.get('label', look)})"


def _variant(settings: dict, key: str, look: str | None) -> dict | None:
    """Variante einer Figur (oder None fuer das normale Aussehen)."""
    if not look or look == "default":
        return None
    c = settings["stories"]["characters"].get(key, {})
    return c.get("variants", {}).get(look)


def variant_refs(settings: dict, refs: dict, wanted: set[tuple[str, str]],
                 demo: bool = False) -> tuple[dict, list[str]]:
    """Vorlagebilder fuer Varianten ({"finn:no_scarf": pfad}, [neu]).
    Fehlt eins, wird es EINMAL aus dem normalen Vorlagebild erzeugt."""
    out, new = {}, []
    for key, look in sorted(wanted):
        v = _variant(settings, key, look)
        if v is None or key not in refs:
            continue
        tag = f"{key}:{look}"
        gemini = _use_gemini(settings) and not demo
        if gemini:
            # alte (OpenAI-)Variante passt nicht zum Gemini-Stil
            path = resolve(f"{GEMINI_OWN_DIR}/{key}_{look}_full.png")
        else:
            path = resolve(v.get("reference")
                           or f"stories/characters/{key}_{look}.png")
        if path.exists():
            out[tag] = path
            continue
        if demo:
            path = resolve(f"assets/output/demo_characters/{key}_{look}.png")
            path.parent.mkdir(parents=True, exist_ok=True)
            _demo_figure(f"{key} {look}", path)
            out[tag] = path
            continue
        name = settings["stories"]["characters"][key]["name"]
        print(f"  Erzeuge Vorlagebild fuer {name} ({look}, einmalig)...")
        cfg = settings["brand_kit"]
        prompt = (
            f"Character design for a children's story series: {name}, exactly "
            "the character in the reference image. Draw exactly the same "
            "character with exactly the same face, fur colours, proportions, "
            f"pose and drawing style, but {v['change']}. Full body, facing "
            "the viewer, the whole body visible from head to feet. "
            f"Draw only {name}. "
            + (f"Style: {GEMINI_STYLE}. {GEMINI_SAFE}" if gemini
               else _style(settings)))
        try:
            try:
                img = _request(prompt + " Isolated character on a "
                               "transparent background, no ground, no "
                               "shadow.", settings, [refs[key]], "1024x1536",
                               cfg["quality"], cfg["model"],
                               background="transparent")
            except ImageRejected:
                img = None
            if img is None or not _has_transparency(img):
                img = _request(prompt + " Isolated on a plain pure white "
                               "background, no ground, no shadow.", settings,
                               [refs[key]], "1024x1536", cfg["quality"],
                               cfg["model"])
                img = _remove_plain_background(img)
        except ImageFatal:
            raise
        except RuntimeError as e:
            # Variante fehlgeschlagen: Folge laeuft mit normalem Aussehen
            print(f"  Variante {tag} nicht erzeugt ({e}), normales Aussehen.")
            continue
        bbox = img.getchannel("A").getbbox()
        if bbox:
            img = img.crop(bbox)
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path)
        out[tag] = path
        new.append(tag)
    return out, new


def characters_sheet(settings: dict, refs: dict, keys: list[str],
                     out_path: Path) -> Path:
    """Uebersicht neuer Figuren neben Little Bear (fuer Telegram)."""
    colors = settings["brand"]["colors"]
    show = ["little_bear"] + [k for k in keys if k != "little_bear"]
    cell_w, cell_h = 520, 720
    sheet = Image.new("RGB", (cell_w * len(show), cell_h + 90),
                      hex_rgb(colors["cream"]))
    d = ImageDraw.Draw(sheet)
    f = font(settings, 44)
    for i, k in enumerate(show):
        if k not in refs:
            continue
        im = Image.open(refs[k]).convert("RGBA")
        im.thumbnail((cell_w - 40, cell_h - 40), Image.LANCZOS)
        x = i * cell_w + (cell_w - im.width) // 2
        y = 20 + (cell_h - 40 - im.height)
        sheet.paste(im, (x, y), im)
        name = display_name(settings, k)
        tw = d.textlength(name, font=f)
        d.text((i * cell_w + (cell_w - tw) / 2, cell_h + 10), name, font=f,
               fill=hex_rgb(colors["dark_brown"]))
    sheet.save(out_path, "JPEG", quality=90)
    return out_path


# --------------------------------------------------------------------------
# Szenenbilder
# --------------------------------------------------------------------------

def scene_prompt(desc: str, keys: list[str], settings: dict,
                 wide_note: str, looks: dict | None = None) -> str:
    cfg = settings["stories"]
    chars = cfg["characters"]
    looks = looks or {}
    parts = [desc.strip()]
    if keys:
        who = []
        for n, k in enumerate(keys, 1):
            c = chars[k]
            v = _variant(settings, k, looks.get(k))
            if v is not None:
                who.append(f"{c['name']} is the character in reference image "
                           f"{n} ({v['description']}). Keep the face, fur "
                           "colour and proportions exactly the same. In this "
                           f"picture {c['name']} is {v['change']}.")
                continue
            extra = (" Keep his face, fur colour, proportions and headphones "
                     "exactly the same." if k == "little_bear" else
                     " Keep the look, colours and clothes exactly the same.")
            who.append(f"{c['name']} is the character in reference image "
                       f"{n} ({c.get('description', '')}).{extra}")
        parts.append(" ".join(who))
        if "finn" in keys:
            parts.append("Wherever the text says 'the fox' or 'the fox "
                         "cub', it means Finn.")
        if {"mama_bear", "papa_bear"} & set(keys):
            parts.append("Only Little Bear wears headphones. Mama Bear and "
                         "Papa Bear are grown-ups, clearly taller than "
                         "Little Bear.")
        parts.append("Do not add any other characters.")
    else:
        parts.append("None of the main characters are in this picture.")
    if cfg.get("world"):
        parts.append(f"The story takes place in {cfg['world']}")
    parts.append(_style(settings))
    parts.append(wide_note)
    return " ".join(p for p in parts if p)


WINTER_WORDS = ("snow", "winter", "frost", "icicle")
WINTER_NOTE = ("This episode takes place in winter: outdoors Honey Hollow is "
               "covered in soft white snow, bare or snowy trees, no flowers "
               "and no green summer meadow.")


def is_winter(episode: dict) -> bool:
    """Spielt die Folge im Winter? (Schnee irgendwo in Bildern/Thumbnail).
    Sonst malt Gemini Szenen ohne 'snow' im Text sommerlich (world)."""
    texts = [s.get("image", "") for s in episode.get("scenes", [])]
    texts.append(episode.get("thumbnail_image") or "")
    low = " ".join(texts).lower()
    return any(w in low for w in WINTER_WORDS)


def gemini_scene_prompt(desc: str, keys: list[str], settings: dict,
                        note: str, looks: dict | None = None,
                        winter: bool = False) -> str:
    """Wie image_generator.build_gemini_prompt (Lieder). Referenzbilder:
    1 = Humbi (immer), danach die anderen Figuren der Szene in der
    Reihenfolge von keys (siehe gemini_ref_order)."""
    cfg = settings["stories"]
    chars = cfg["characters"]
    looks = looks or {}
    parts = [f"Create an image. {desc.strip()}"]
    lb = chars["little_bear"]["name"]
    if "little_bear" in keys:
        v = _variant(settings, "little_bear", looks.get("little_bear"))
        parts.append(
            f"The main character {lb} is the little bear cub with headphones "
            "from the first attached reference image. Keep his face, fur "
            "colour, proportions and headphones exactly the same "
            f"({GEMINI_MASCOT})."
            + (f" In this picture {lb} is {v['change']}." if v else ""))
    else:
        parts.append(
            "The first attached reference image (a bear cub with headphones) "
            f"only shows the drawing style. {lb} is NOT in this picture: do "
            "not draw that bear cub.")
    others = [k for k in keys if k != "little_bear"]
    for n, k in enumerate(others, 2):
        c = chars[k]
        v = _variant(settings, k, looks.get(k))
        if v is not None:
            parts.append(f"{c['name']} is the character in attached reference "
                         f"image {n} ({v['description']}). Keep the face, fur "
                         "colour and proportions exactly the same. In this "
                         f"picture {c['name']} is {v['change']}.")
        else:
            # ohne Text-Beschreibung: die alten Beschreibungen passen nicht
            # immer zur Gemini-Vorlage (z. B. Brille, Schuerze)
            parts.append(f"{c['name']} looks exactly like attached reference "
                         f"image {n}, in the same style. Keep the look, "
                         "colours and clothes exactly the same.")
    if "finn" in keys:
        parts.append("Wherever the text says 'the fox' or 'the fox cub', it "
                     "means Finn.")
    if {"mama_bear", "papa_bear"} & set(keys):
        parts.append(f"Only {lb} wears headphones. Mama Bear and Papa Bear "
                     f"are grown-ups, clearly taller than {lb}.")
    if keys:
        parts.append("Do not add any other characters.")
    else:
        parts.append("None of the main characters are in this picture.")
    if cfg.get("world"):
        parts.append(f"The story takes place in {cfg['world']}")
    if winter:
        parts.append(WINTER_NOTE)
    parts.append("Figurative phrases are not drawn literally (for example "
                 "'eyes light up' means happy, sparkling eyes, nothing "
                 "glows).")
    parts.append(f"Style: {GEMINI_STYLE}.")
    parts.append(note)
    parts.append(GEMINI_SAFE)
    return " ".join(p for p in parts if p)


def gemini_ref_order(keys: list[str]) -> list[str]:
    """Humbi immer zuerst, danach die anderen Figuren der Szene."""
    return ["little_bear"] + [k for k in keys if k != "little_bear"]


GEMINI_SCENE_NOTE = GEMINI_FRAME
GEMINI_THUMB_NOTE = (
    "Wide 16:9 landscape composition. YouTube thumbnail picture: bright, "
    "cheerful and high contrast, the characters are big and fill the lower "
    "two thirds of the picture, the top third is simple sky or soft foliage "
    "(a title will be placed there), the bottom-right corner is plain. "
    f"{GEMINI_EDGE}")

SCENE_NOTE = ("Wide 16:9 landscape composition. Keep faces and the main "
              "action in the upper two thirds; the bottom quarter is calm and "
              "simple (subtitles appear there).")
THUMB_NOTE = ("YouTube thumbnail picture: bright, cheerful and high contrast, "
              "the characters are big and fill the lower two thirds of the "
              "picture, the top third is simple sky or soft foliage (a title "
              "will be placed there), the bottom-right corner is plain.")


def _fallback_desc(keys: list[str], settings: dict) -> str:
    names = [settings["stories"]["characters"][k]["name"] for k in keys]
    return (" and ".join(names) + " smiling together in Honey Hollow."
            if names else "A calm, sunny view of Honey Hollow.")


def _fallback_prompt(keys: list[str], settings: dict, note: str,
                     looks: dict | None = None) -> str:
    return scene_prompt(_fallback_desc(keys, settings), keys, settings, note,
                        looks)


def _demo_image(desc: str, keys: list[str], settings: dict, out: Path,
                seed: int) -> None:
    w, h = 1536, 1024
    bg = card_background(settings, w, h, seed=seed).convert("RGB")
    d = ImageDraw.Draw(bg)
    f = font(settings, 40)
    words, lines, cur = desc.split(), [], ""
    for wd in words:
        if len(cur) + len(wd) > 48:
            lines.append(cur)
            cur = wd
        else:
            cur = (cur + " " + wd).strip()
    lines.append(cur)
    for i, ln in enumerate(lines[:6]):
        d.text((60, 60 + i * 52), ln, font=f, fill=(92, 58, 30))
    palette = ["#A47551", "#F08A3C", "#E7A0B4", "#7FB3E0", "#8C6A4F"]
    for i, k in enumerate(keys):
        x = 300 + i * 380
        d.ellipse([x, 420, x + 300, 720], fill=palette[i % len(palette)])
        d.text((x + 40, 740), k, font=f, fill=(92, 58, 30))
    out.parent.mkdir(parents=True, exist_ok=True)
    bg.save(out)


def _demo_figure(name: str, out: Path) -> None:
    im = Image.new("RGBA", (600, 900), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([100, 80, 500, 480], fill=(164, 117, 81, 255))
    d.ellipse([60, 420, 540, 880], fill=(164, 117, 81, 255))
    d.text((180, 250), name, fill=(255, 255, 255, 255))
    im.save(out)


def _make_one(job: dict, settings: dict, refs: dict, demo: bool) -> dict:
    out: Path = job["out"]
    if out.exists():
        return {**job, "ok": True}
    keys = [k for k in job["keys"] if k in refs]
    if demo:
        _demo_image(job["desc"], keys, settings, out, job["seed"])
        return {**job, "ok": True}
    c = _cfg(settings)
    looks = job.get("looks") or {}
    # Variante nur, wenn ihr Vorlagebild da ist; sonst normales Aussehen
    looks = {k: v for k, v in looks.items() if f"{k}:{v}" in refs}
    if _use_gemini(settings):
        ref_paths = [refs.get(f"{k}:{looks.get(k)}", refs[k])
                     for k in gemini_ref_order(keys)]
        note = (GEMINI_THUMB_NOTE if job["note"] == THUMB_NOTE
                else GEMINI_SCENE_NOTE)
        winter = job.get("winter", False)
        prompts = [gemini_scene_prompt(job["desc"], keys, settings, note,
                                       looks, winter),
                   gemini_scene_prompt(_fallback_desc(keys, settings), keys,
                                       settings, note, looks, winter)]
    else:
        ref_paths = [refs.get(f"{k}:{looks.get(k)}", refs[k]) for k in keys]
        prompts = [scene_prompt(job["desc"], keys, settings, job["note"],
                                looks),
                   _fallback_prompt(keys, settings, job["note"], looks)]
    for attempt, prompt in enumerate(prompts):
        try:
            img = _request(prompt, settings, ref_paths, c["size"],
                           c["quality"], c["model"])
            img.convert("RGB").save(out)
            return {**job, "ok": True, "simplified": attempt > 0}
        except ImageRejected as e:
            print(f"  Bild {out.name} abgelehnt ({e}), versuche es einfacher...")
        except ImageFatal:
            raise
        except RuntimeError as e:
            # z. B. Serverfehler nach mehreren Versuchen: Bild auslassen
            print(f"  Bild {out.name} fehlgeschlagen ({e}).")
            break
    return {**job, "ok": False}


def scene_images(episode: dict, settings: dict, out_dir: Path,
                 demo: bool = False) -> dict:
    """Erzeugt alle Szenenbilder und das Thumbnail-Bild.

    Rueckgabe: {"scenes": {szenen_index: pfad}, "thumbnail": pfad|None,
                "new_characters": [...], "refs": {...}, "notes": [...]}"""
    out_dir.mkdir(parents=True, exist_ok=True)
    needed = set()
    for s in episode["scenes"]:
        needed.update(s.get("characters", []))
    refs, new_chars = character_refs(settings, demo, needed)
    missing = sorted(k for k in needed if k not in refs)
    ep_looks = episode.get("looks") or {}
    winter = is_winter(episode)

    jobs = []
    for i, s in enumerate(episode["scenes"]):
        if s["type"] != "scene":
            continue
        keys = s.get("characters", [])
        looks = {k: v for k, v in {**ep_looks, **(s.get("looks") or {})}
                 .items() if k in keys}
        jobs.append({"index": i, "desc": s["image"], "keys": keys,
                     "looks": looks, "note": SCENE_NOTE,
                     "out": out_dir / f"scene_{i:02d}.png", "seed": i,
                     "winter": winter})
    thumb_desc = episode.get("thumbnail_image")
    if thumb_desc:
        thumb_keys = episode.get("thumbnail_characters")
        if thumb_keys is None:
            low = thumb_desc.lower()
            thumb_keys = ["little_bear"] + (
                ["finn"] if "fox" in low or "finn" in low else [])
        t_looks = episode.get("thumbnail_looks", ep_looks) or {}
        jobs.append({"index": -1, "desc": thumb_desc, "keys": thumb_keys,
                     "looks": {k: v for k, v in t_looks.items()
                               if k in thumb_keys},
                     "note": THUMB_NOTE, "out": out_dir / "thumb_base.png",
                     "seed": 99, "winter": winter})

    # Vorlagebilder fuer Varianten (z. B. Finn ohne Schal), einmalig
    wanted = {(k, v) for j in jobs for k, v in j["looks"].items()
              if _variant(settings, k, v) is not None}
    unknown = sorted({f"{k}:{v}" for j in jobs for k, v in j["looks"].items()
                      if v and v != "default"
                      and _variant(settings, k, v) is None})
    if unknown:
        print("  Hinweis: unbekannte Variante(n) " + ", ".join(unknown)
              + ", normales Aussehen wird verwendet.")
    if wanted:
        v_refs, v_new = variant_refs(settings, refs, wanted, demo)
        refs = {**refs, **v_refs}
        new_chars = new_chars + v_new

    workers = 1 if demo else _cfg(settings)["workers"]
    print(f"  {len(jobs)} Bilder ({workers} gleichzeitig)...")
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(_make_one, j, settings, refs, demo)
                   for j in jobs]
        results = [f.result() for f in futures]
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown()

    scenes, notes, thumb, last_ok = {}, [], None, None
    for r in results:
        if r["index"] == -1:
            thumb = r["out"] if r["ok"] else None
            continue
        if r["ok"]:
            scenes[r["index"]] = r["out"]
            last_ok = r["out"]
            if r.get("simplified"):
                notes.append(f"Bild {r['index']} wurde vereinfacht.")
        else:
            notes.append(f"Bild {r['index']} fehlt (abgelehnt), vorheriges "
                         "Bild wird gezeigt.")
            if last_ok:
                scenes[r["index"]] = last_ok
    if not scenes:
        raise RuntimeError("Keine Szenenbilder erzeugt.")
    # fehlende erste Bilder mit dem ersten vorhandenen auffuellen
    first = scenes[min(scenes)]
    for r in results:
        if r["index"] >= 0 and r["index"] not in scenes:
            scenes[r["index"]] = first
    if missing:
        notes.append("Ohne Vorlagebild: " + ", ".join(missing))
    return {"scenes": scenes, "thumbnail": thumb, "new_characters": new_chars,
            "refs": refs, "notes": notes}
